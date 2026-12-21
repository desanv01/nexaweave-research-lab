"""
图谱相关API路由
采用项目上下文机制，服务端持久化状态
"""

import os
import re
import traceback
import threading
import time
import uuid
from contextlib import ExitStack, nullcontext
from flask import request, jsonify
from werkzeug.exceptions import RequestEntityTooLarge
from zep_cloud import NotFoundError

from . import graph_bp
from ..config import Config
from ..services.ontology_generator import OntologyGenerator
from ..services.graph_builder import GraphBuilderService
from ..services import graph_recovery as recovery
from ..services.graph_recovery import GraphConflict, require
from ..services.text_processor import TextProcessor
from ..utils import parser_process
from ..utils.file_parser import (
    InvalidSourceError, MalformedDocumentError, ParseLimitError, ParseLimits,
    UnsupportedDocumentError,
)
from ..utils.parser_process import (
    ParserFailedError, ParserProtocolError, ParserTimeoutError,
    extract_text_isolated,
)
from ..utils.upload_admission import (
    DEFAULT_UPLOAD_POLICY, UploadAdmissionError, UploadLimitError,
    UploadWriteError, admit_ontology_upload,
)
from ..utils.logger import get_logger
from ..utils.locale import t, get_locale, set_locale
from ..utils.zep_lifecycle import get_graph_readers, graph_lifecycle_lock
from ..models.task import TaskManager, TaskStatus
from ..models.project import ProjectManager, ProjectStatus
from ..services.simulation_manager import SimulationManager
from ..services.simulation_runner import SimulationRunner, RunnerStatus
from ..services.zep_graph_memory_updater import ZepGraphMemoryManager
from ..utils.llm_client import LLMResponseError
from ..utils.zep import call_zep_read_with_retry
from ..utils.safe_paths import InvalidResourcePath, validate_resource_id, safe_path


@graph_bp.before_request
def _validate_storage_ids():
    values = []
    if 'project_id' in (request.view_args or {}):
        values.append(request.view_args['project_id'])
    body = request.get_json(silent=True)
    if isinstance(body, dict) and 'project_id' in body:
        values.append(body['project_id'])
    try:
        for project_id in values:
            validate_resource_id(project_id)
            for parts in ((), ('project.json',), ('extracted_text.txt',), ('files',)):
                safe_path(ProjectManager.PROJECTS_DIR, project_id, *parts)
    except InvalidResourcePath:
        return jsonify({'success': False, 'error': 'Invalid resource path'}), 400


@graph_bp.errorhandler(InvalidResourcePath)
def _invalid_storage_path(_error):
    return jsonify({'success': False, 'error': 'Invalid resource path'}), 400

# 获取日志器
logger = get_logger('nexaweave.api')
_build_locks: dict[str, threading.Lock] = {}
_build_locks_guard = threading.Lock()
_ontology_upload_slots = threading.BoundedSemaphore(2)
UPLOAD_POLICY = DEFAULT_UPLOAD_POLICY


class GraphInUseError(RuntimeError):
    pass


@graph_bp.errorhandler(GraphConflict)
@graph_bp.errorhandler(BlockingIOError)
def _graph_conflict(error):
    reason = str(error) if isinstance(error, GraphConflict) else "Graph operation in progress"
    return jsonify(success=False, error=reason, recoverable=True), 409


def _active_graph_consumers(graph_id: str, *, deleting=False) -> list[str]:
    active = {
        f"report:{reader_id}"
        for reader_id in get_graph_readers(graph_id)
    }
    for simulation_id in ZepGraphMemoryManager.get_simulation_ids_for_graph(graph_id):
        finalization_lock = SimulationRunner._finalization_lock(simulation_id)
        if not finalization_lock.acquire(blocking=False):
            active.add(simulation_id)
            continue
        try:
            run_state = SimulationRunner.get_run_state(simulation_id)
            if deleting and run_state and run_state.runner_status == RunnerStatus.FAILED:
                # Only explicit deletion can discard an inactive updater.
                ZepGraphMemoryManager.discard_inactive_updater(simulation_id)
                SimulationRunner._graph_memory_enabled.pop(simulation_id, None)
                continue
            active.add(simulation_id)
        finally:
            finalization_lock.release()
    active_runner_statuses = {
        RunnerStatus.STARTING,
        RunnerStatus.RUNNING,
        RunnerStatus.PAUSED,
        RunnerStatus.STOPPING,
    }
    for simulation in SimulationManager().list_simulations():
        if simulation.graph_id != graph_id:
            continue
        run_state = SimulationRunner.get_run_state(simulation.simulation_id)
        if run_state and run_state.runner_status in active_runner_statuses:
            active.add(simulation.simulation_id)
    return sorted(active)


def _delete_cloud_graph_if_present(graph_id: str | None) -> None:
    """Delete a referenced Cloud graph without retrying the mutation."""

    if not graph_id:
        return
    # Keep the consumer check and Cloud mutation in one critical section. The
    # callers that also clear local references hold this re-entrant lock around
    # both operations.
    with graph_lifecycle_lock(graph_id):
        active_simulations = _active_graph_consumers(graph_id, deleting=True)
        if active_simulations:
            raise GraphInUseError(
                f"Graph {graph_id} is in use by active consumer(s): "
                f"{', '.join(active_simulations)}"
            )
        try:
            GraphBuilderService(api_key=Config.ZEP_API_KEY).delete_graph(graph_id)
        except NotFoundError:
            logger.info("Zep Cloud graph already absent: %s", graph_id)


def _clear_project_graph_reference(project) -> None:
    project.graph_id = None
    project.graph_build_task_id = None
    project.zep_batch_id = None
    project.zep_batch_operation_id = None
    project.graph_receipt = None
    project.graph_draft = None
    project.error = None


def _retain(project, *, draft=False):
    state = project.graph_draft if draft else project.graph_receipt
    graph_id = state["graph_id"] if state else project.graph_id
    if graph_id:
        generation = (state["generation"] if state else
                      (project.graph_draft or {}).get("prior_generation", project.graph_generation))
        if draft:
            for action in project.graph_actions:
                if action["mode"] == "replace" and action["generation"] == generation:
                    action["state"] = "retained"
        project.graph_history.append(dict(
            graph_id=graph_id, generation=generation,
            batch_id=state["batch_id"] if state else project.zep_batch_id,
            operation_id=state["operation_id"] if state else project.zep_batch_operation_id,
            draft=draft, receipt=state, deleted=False,
        ))


def _review(project, data, mode):
    require(type(data) is dict and type(data.get("expected_generation")) is int
            and "expected_graph_id" in data and "expected_draft_id" in data,
            "Review the current graph and generation first")
    operation_id = data.get("operation_id")
    require(type(operation_id) is str and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", operation_id),
            "A distinct operation ID is required")
    intent = recovery.fingerprint([mode, data])
    for receipt in project.graph_actions:
        if receipt["operation_id"] == operation_id:
            require(receipt["fingerprint"] == intent, "Graph operation identity conflict")
            return receipt, True
    require(operation_id != project.zep_batch_operation_id
            and operation_id != (project.graph_draft or {}).get("operation_id")
            and all(item["operation_id"] != operation_id for item in project.graph_history),
            "Use a new operation ID for a reset or replacement")
    require(data["expected_generation"] == project.graph_generation
            and data["expected_graph_id"] == project.graph_id
            and data["expected_draft_id"] == (project.graph_draft or {}).get("graph_id"),
            "The reviewed graph generation has changed")
    return dict(operation_id=operation_id, fingerprint=intent, mode=mode,
                previous_graph_id=project.graph_id, previous_draft_id=data["expected_draft_id"],
                expected_generation=project.graph_generation, generation=project.graph_generation + 1), False


def _graph_state(project):
    draft = project.graph_draft
    return dict(generation=project.graph_generation, graph_id=project.graph_id,
                draft_id=draft["graph_id"] if draft else None,
                phase=draft["phase"] if draft else None,
                operation_id=draft["operation_id"] if draft else project.zep_batch_operation_id,
                batch_id=draft["batch_id"] if draft else project.zep_batch_id,
                verified=len(draft["receipts"]) if draft else None,
                expected=len(draft["chunk_hashes"]) if draft else None,
                history=[{k: entry[k] for k in ("generation", "graph_id", "draft", "deleted")}
                         for entry in project.graph_history])


def _project_build_lock(project_id: str) -> threading.Lock:
    with _build_locks_guard:
        return _build_locks.setdefault(project_id, threading.Lock())


def _project_has_active_build(project) -> bool:
    if project.status != ProjectStatus.GRAPH_BUILDING:
        return False
    if not project.graph_build_task_id:
        return False
    task = TaskManager().get_task(project.graph_build_task_id)
    return bool(
        task
        and task.status in {TaskStatus.PENDING, TaskStatus.PROCESSING}
    )


def allowed_file(filename: str) -> bool:
    """检查文件扩展名是否允许"""
    if not filename or '.' not in filename:
        return False
    ext = os.path.splitext(filename)[1].lower().lstrip('.')
    return ext in Config.ALLOWED_EXTENSIONS


# ============== 项目管理接口 ==============

@graph_bp.route('/project/<project_id>', methods=['GET'])
def get_project(project_id: str):
    """
    获取项目详情
    """
    project = ProjectManager.get_project(project_id)
    
    if not project:
        return jsonify({
            "success": False,
            "error": t('api.projectNotFound', id=project_id)
        }), 404

    return jsonify({
        "success": True,
        "data": project.to_dict(),
        "graph_recovery": _graph_state(project)
    })


@graph_bp.route('/project/list', methods=['GET'])
def list_projects():
    """
    列出所有项目
    """
    limit = request.args.get('limit', 50, type=int)
    projects = ProjectManager.list_projects(limit=limit)
    
    return jsonify({
        "success": True,
        "data": [p.to_dict() for p in projects],
        "count": len(projects)
    })


@graph_bp.route('/project/<project_id>', methods=['DELETE'])
def delete_project(project_id: str):
    with _project_build_lock(project_id), ProjectManager.graph_owner(project_id):
        return _delete_project_impl(project_id)


def _delete_project_impl(project_id: str):
    """
    删除项目
    """
    project = ProjectManager.get_project(project_id)
    if not project:
        return jsonify({
            "success": False,
            "error": t('api.projectNotFound', id=project_id)
        }), 404
    if project.graph_draft or any(not item["deleted"] for item in project.graph_history):
        return jsonify(success=False, error="Resolve or explicitly delete retained graphs first"), 409
    if project.status == ProjectStatus.GRAPH_BUILDING or (project.graph_id and project.status == ProjectStatus.FAILED):
        return jsonify({
            "success": False,
            "error": t('api.graphBuilding')
        }), 409

    graph_id = project.graph_id
    graph_guard = (
        graph_lifecycle_lock(graph_id) if graph_id else nullcontext()
    )
    with graph_guard:
        try:
            _delete_cloud_graph_if_present(graph_id)
        except GraphInUseError as error:
            return jsonify({"success": False, "error": str(error)}), 409
        # The local reference remains protected until it is removed, so a new
        # simulation cannot claim the just-deleted graph in between.
        success = ProjectManager.delete_project(project_id)
    
    if not success:
        return jsonify({
            "success": False,
            "error": t('api.projectDeleteFailed', id=project_id)
        }), 404

    return jsonify({
        "success": True,
        "message": t('api.projectDeleted', id=project_id)
    })


@graph_bp.route('/project/<project_id>/reset', methods=['POST'])
def reset_project(project_id: str):
    try:
        with _project_build_lock(project_id), ProjectManager.graph_owner(project_id):
            return _reset_project_impl(project_id)
    except (GraphConflict, BlockingIOError) as error:
        return _graph_conflict(error)


def _reset_project_impl(project_id: str):
    """
    重置项目状态（用于重新构建图谱）
    """
    project = ProjectManager.get_project(project_id)
    
    if not project:
        return jsonify({
            "success": False,
            "error": t('api.projectNotFound', id=project_id)
        }), 404

    data = request.get_json(silent=True)
    receipt, replay = _review(project, data, "reset")
    if replay:
        return jsonify(success=True, data=receipt, reused=True)
    require(not _project_has_active_build(project), "Graph operation in progress")
    graph_id = project.graph_id
    with graph_lifecycle_lock(graph_id) if graph_id else nullcontext():
        active = _active_graph_consumers(graph_id) if graph_id else []
        require(not active, "Graph in use: " + ", ".join(active))
        _retain(project)
        if project.graph_draft:
            _retain(project, draft=True)
        _clear_project_graph_reference(project)
        project.graph_generation = receipt["generation"]
        project.status = ProjectStatus.ONTOLOGY_GENERATED if project.ontology else ProjectStatus.CREATED
        receipt.update(state="completed", retained=True, graph_id=None)
        project.graph_actions.append(receipt)
        ProjectManager.save_project(project)
    return jsonify(success=True, message=t('api.projectReset', id=project_id), data=receipt, reused=False)


# ============== 接口1：上传文件并生成本体 ==============


def _mark_failed_upload(project, code, message):
    project.status = ProjectStatus.FAILED
    project.error = f"{code}: {message}"
    try:
        ProjectManager.save_project(project)
    except Exception:
        logger.error("Failed to persist failed ontology upload project")


def _upload_failure(code, message, status, project=None):
    payload = {"success": False, "error": message, "error_code": code}
    if project is not None:
        _mark_failed_upload(project, code, message)
        payload["data"] = {"project_id": project.project_id}
    return jsonify(payload), status


def _upload_failure_for_error(error, project):
    if isinstance(error, (UploadLimitError, ParseLimitError)):
        return _upload_failure("upload_limit_exceeded", "Upload limit exceeded", 413, project)
    if isinstance(error, ParserTimeoutError):
        return _upload_failure("parser_timeout", "Document extraction timed out", 504, project)
    if isinstance(error, (MalformedDocumentError, UnsupportedDocumentError, InvalidSourceError)):
        return _upload_failure("invalid_document", "Document could not be extracted", 422, project)
    if isinstance(error, (ParserFailedError, ParserProtocolError, FileNotFoundError)):
        return _upload_failure("parser_unavailable", "Document extraction unavailable", 503, project)
    return _upload_failure("upload_storage_failed", "Upload processing unavailable", 503, project)


def _phase_remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ParserTimeoutError()
    return remaining


_SCANNED_PDF_UPLOAD_MAX_BYTES = 2 * 1024 * 1024


def _save_and_extract_ontology_sources(project, uploads, policy, deadline, *, ocr_language="eng"):
    limits = ParseLimits(
        max_file_bytes=policy.max_file_bytes,
        max_text_chars=policy.max_text_chars,
        max_pdf_pages=policy.max_pdf_pages,
        max_files=policy.max_files,
        max_aggregate_chars=policy.max_aggregate_chars,
    )
    document_texts = []
    combined_parts = []
    total_file_bytes = 0
    total_chars = 0
    for upload in uploads:
        _phase_remaining(deadline)
        remaining_bytes = policy.max_total_bytes - total_file_bytes
        if remaining_bytes <= 0:
            raise UploadLimitError()
        file_info = ProjectManager.save_file_to_project(
            project.project_id,
            upload,
            upload.filename,
            max_bytes=min(policy.max_file_bytes, remaining_bytes),
        )
        total_file_bytes += file_info["size"]
        project.files.append({
            "filename": file_info["original_filename"],
            "size": file_info["size"],
        })
        remaining = _phase_remaining(deadline)
        text = extract_text_isolated(
            file_info["path"],
            limits=limits,
            timeout_seconds=min(policy.child_seconds, remaining),
        )
        is_pdf = os.path.splitext(file_info["original_filename"])[1].lower() == ".pdf"
        if (Config.SCANNED_PDF_OCR_ENABLED and not text.strip()
                and file_info["size"] <= _SCANNED_PDF_UPLOAD_MAX_BYTES
                and is_pdf):
            remaining = _phase_remaining(deadline)
            recognize = getattr(parser_process, "extract_scanned_pdf_text_isolated", None)
            if not callable(recognize):
                raise ParserFailedError()
            try:
                text = recognize(
                    file_info["path"], limits=limits,
                    timeout_seconds=min(policy.child_seconds, remaining),
                    **({"ocr_language": ocr_language} if ocr_language != "eng" else {}),
                )
            except (MalformedDocumentError, UnsupportedDocumentError):
                # The ordinary parser already admitted this blank PDF. An
                # unsupported OCR shape follows the existing no-text response.
                pass
        text = TextProcessor.preprocess_text(text)
        if is_pdf and not text.strip():
            # Do not generate a whole-batch ontology with an unreadable PDF omitted.
            return None, None
        part = f"\n\n=== {file_info['original_filename']} ===\n{text}"
        if total_chars + len(part) > policy.max_aggregate_chars:
            raise ParseLimitError()
        total_chars += len(part)
        document_texts.append(text)
        combined_parts.append(part)
    _phase_remaining(deadline)
    if not any(text.strip() for text in document_texts):
        return None, None
    combined = "".join(combined_parts)
    project.total_text_length = total_chars
    ProjectManager.save_extracted_text(project.project_id, combined)
    _phase_remaining(deadline)
    return document_texts, combined


@graph_bp.route('/ontology/generate', methods=['POST'])
def generate_ontology():
    """
    接口1：上传文件，分析生成本体定义
    
    请求方式：multipart/form-data
    
    参数：
        files: 上传的文件（PDF/MD/TXT），可多个
        simulation_requirement: 模拟需求描述（必填）
        project_name: 项目名称（可选）
        additional_context: 额外说明（可选）
        
    返回：
        {
            "success": true,
            "data": {
                "project_id": "proj_xxxx",
                "ontology": {
                    "entity_types": [...],
                    "edge_types": [...],
                    "analysis_summary": "..."
                },
                "files": [...],
                "total_text_length": 12345
            }
        }
    """
    project = None
    try:
        logger.info("=== 开始生成本体定义 ===")
        try:
            simulation_requirement, project_name, additional_context, uploaded_files = (
                admit_ontology_upload(request.form, request.files, UPLOAD_POLICY)
            )
            languages = request.form.getlist("ocr_language") or ["eng"]
            if len(languages) != 1 or languages[0] not in {"eng", "msa", "chi_sim"}:
                return _upload_failure("invalid_upload_fields", "Invalid OCR language", 400)
        except RequestEntityTooLarge:
            return _upload_failure("request_too_large", "Request too large", 413)
        except UploadAdmissionError as error:
            return _upload_failure(error.code, error.message, error.status)
        except Exception:
            return _upload_failure("invalid_upload_fields", "Invalid upload fields", 400)

        if not _ontology_upload_slots.acquire(blocking=False):
            return _upload_failure("parser_busy", "Upload processing busy", 503)
        try:
            deadline = time.monotonic() + UPLOAD_POLICY.phase_seconds
            project = ProjectManager.create_project(name=project_name)
            project.simulation_requirement = simulation_requirement
            document_texts, all_text = _save_and_extract_ontology_sources(
                project, uploaded_files, UPLOAD_POLICY, deadline, ocr_language=languages[0]
            )
            if document_texts is None:
                return _upload_failure(
                    "no_extractable_text", "No extractable text", 422, project
                )
        except (KeyboardInterrupt, SystemExit, GeneratorExit):
            if project is not None:
                _mark_failed_upload(
                    project, "upload_cancelled", "Upload processing cancelled"
                )
            raise
        except Exception as error:
            return _upload_failure_for_error(error, project)
        finally:
            _ontology_upload_slots.release()

        logger.info("文本提取完成，共 %s 字符", len(all_text))
        
        # 生成本体
        logger.info("调用 LLM 生成本体定义...")
        generator = OntologyGenerator()
        ontology = generator.generate(
            document_texts=document_texts,
            simulation_requirement=simulation_requirement,
            additional_context=additional_context if additional_context else None
        )
        
        # 保存本体到项目
        entity_count = len(ontology.get("entity_types", []))
        edge_count = len(ontology.get("edge_types", []))
        logger.info(f"本体生成完成: {entity_count} 个实体类型, {edge_count} 个关系类型")
        
        project.ontology = {
            "entity_types": ontology.get("entity_types", []),
            "edge_types": ontology.get("edge_types", [])
        }
        project.analysis_summary = ontology.get("analysis_summary", "")
        project.status = ProjectStatus.ONTOLOGY_GENERATED
        ProjectManager.save_project(project)
        logger.info(f"=== 本体生成完成 === 项目ID: {project.project_id}")
        
        return jsonify({
            "success": True,
            "data": {
                "project_id": project.project_id,
                "project_name": project.name,
                "ontology": project.ontology,
                "analysis_summary": project.analysis_summary,
                "files": project.files,
                "total_text_length": project.total_text_length
            }
        })
        
    except InvalidResourcePath:
        raise
    except Exception as error:
        provider_status = getattr(error, "status_code", None)
        request_id = getattr(error, "request_id", None)

        if isinstance(error, LLMResponseError):
            public_error = str(error)
            response_status = 502
            logger.exception("LLM returned an unusable ontology response")
        elif isinstance(provider_status, int):
            public_error = f"LLM provider request failed (HTTP {provider_status})"
            if request_id:
                safe_request_id = re.sub(
                    r"[^a-zA-Z0-9._:-]", "", str(request_id)
                )[:128]
                if safe_request_id:
                    public_error += f" (request_id: {safe_request_id})"
            response_status = 502
            # Provider exception bodies may echo request content. Keep the
            # server log useful without serializing the exception body.
            logger.error(
                "Ontology provider request failed: type=%s status=%s request_id=%s",
                type(error).__name__,
                provider_status,
                request_id or "unknown",
            )
        else:
            public_error = "Ontology generation failed; check the server logs"
            response_status = 500
            logger.exception("Unexpected ontology generation failure")

        response_data = None
        if project is not None:
            project.status = ProjectStatus.FAILED
            project.error = public_error
            try:
                ProjectManager.save_project(project)
            except InvalidResourcePath:
                raise
            except Exception:
                logger.exception(
                    "Failed to persist ontology failure for project %s",
                    project.project_id,
                )
            response_data = {"project_id": project.project_id}

        payload = {
            "success": False,
            "error": public_error,
        }
        if response_data is not None:
            payload["data"] = response_data
        return jsonify(payload), response_status


# ============== 接口2：构建图谱 ==============

@graph_bp.route('/build', methods=['POST'])
def build_graph():
    """Initial build, read-only verification, explicit recovery or reviewed replacement."""
    data = request.get_json(silent=True)
    if type(data) is not dict or not data.get("project_id"):
        return jsonify(success=False, error=t("api.requireProjectId")), 400
    project_id = validate_resource_id(data["project_id"])
    if type(data.get("force", False)) is not bool:
        return jsonify(success=False, error="force must be a JSON boolean"), 400
    action = data.get("action", "build")
    if action not in ("build", "verify", "recover", "replace"):
        return jsonify(success=False, error="Invalid graph action"), 400
    if not Config.ZEP_API_KEY:
        return jsonify(success=False, error=t("api.zepApiKeyMissing")), 500
    try:
        with _project_build_lock(project_id):
            project = ProjectManager.get_project(project_id)
            if not project:
                return jsonify(success=False, error=t("api.projectNotFound", id=project_id)), 404
            if _project_has_active_build(project) and action == "build":
                return _existing_build(project)
            with ProjectManager.graph_owner(project_id):
                project = ProjectManager.get_project(project_id)
                require(project is not None and project.project_id == project_id)
                result, worker = _claim_graph(project, data, action)
            if worker:
                try:
                    threading.Thread(target=worker, daemon=True).start()
                except Exception:
                    # The durable draft is still held. Do not let an in-memory
                    # pending task prevent the next explicit recovery.
                    TaskManager().update_task(project.graph_build_task_id, status=TaskStatus.FAILED,
                                              error="Graph worker startup is unconfirmed")
                    raise
            return result
    except (GraphConflict, BlockingIOError) as error:
        return _graph_conflict(error)
    except InvalidResourcePath:
        raise
    except Exception:
        return jsonify(success=False, error="Graph operation could not be verified", recoverable=True), 503


def _existing_build(project):
    return jsonify(success=True, data=dict(project_id=project.project_id, task_id=project.graph_build_task_id,
                   graph_id=project.graph_id, reused=True, generation=project.graph_generation,
                   state="completed" if project.status == ProjectStatus.GRAPH_COMPLETED else "running"))


def _claim_graph(project, data, action):
    project_id = project.project_id
    replacement = action == "replace"
    if replacement:
        receipt, replay = _review(project, data, action)
        if replay:
            return jsonify(success=True, data=dict(receipt, reused=True, draft_id=receipt["graph_id"])), None
    if (action == "recover" and project.status == ProjectStatus.GRAPH_COMPLETED
            and (project.graph_receipt or {}).get("recovery_request") == recovery.fingerprint(data)):
        return _existing_build(project), None
    require(not _project_has_active_build(project), "Graph operation in progress")
    require(not data.get("force") or replacement, "Review a separate replacement operation first")
    if action == "build" and project.status == ProjectStatus.GRAPH_COMPLETED:
        return _existing_build(project), None
    if project.status == ProjectStatus.CREATED or not project.ontology:
        return (jsonify(success=False, error=t('api.ontologyNotGenerated')), 400), None

    draft = project.graph_draft
    interrupted = bool(draft or project.graph_id or project.graph_build_task_id
                       or project.zep_batch_id or project.zep_batch_operation_id
                       or project.status in (ProjectStatus.GRAPH_BUILDING, ProjectStatus.FAILED))
    if action == "build" and not interrupted:
        require(not project.graph_generation and not project.graph_actions and not project.graph_history,
                "Review the new graph generation before building after a reset")
    if action in ("verify", "recover"):
        require(type(data.get("expected_generation")) is int
                and data["expected_generation"] == project.graph_generation
                and data.get("expected_graph_id", object()) == project.graph_id
                and data.get("expected_draft_id", object()) == (draft or {}).get("graph_id")
                and data.get("operation_id") == (draft or {}).get("operation_id", project.zep_batch_operation_id),
                "The reviewed graph operation has changed")
        require(interrupted, "No graph operation to recover")
        if project.status == ProjectStatus.GRAPH_COMPLETED and action == "recover":
            return _existing_build(project), None
    if interrupted and not replacement and not draft:
        require(project.graph_id and project.zep_batch_operation_id,
                "Previous graph retained. Review a separate replacement")
    if draft and action == "build":
        require(draft["phase"] in ("processing", "verified"),
                "Previous graph retained. Verify the draft or explicitly request recovery")

    size = data.get("chunk_size", project.chunk_size)
    overlap = data.get("chunk_overlap", project.chunk_overlap)
    name = data.get("graph_name", project.name or "NexaWeave Graph")
    if (type(size) is not int or type(overlap) is not int or not 0 <= overlap < size
            or type(name) is not str or not name.strip() or len(name) > 512):
        return (jsonify(success=False, error="Invalid graph name or chunk settings"), 400), None
    text = ProjectManager.get_extracted_text(project_id)
    if not text:
        return (jsonify(success=False, error=t("api.textNotFound")), 400), None
    chunks = TextProcessor.split_text(text, chunk_size=size, overlap=overlap)
    GraphBuilderService.validate_batch_chunks(chunks)
    resume = interrupted and not replacement
    if resume:
        require((size, overlap) == (project.chunk_size, project.chunk_overlap))
        revision = recovery.source_revision(project, text)
        if draft is None:
            # Old snapshots did not record the last add intent. No missing
            # item can be inferred unsent, even if the draft looks empty.
            draft = project.graph_receipt or recovery.new_draft(
                project.graph_id, project.zep_batch_operation_id, chunks, revision, project.graph_generation)
            if not project.graph_receipt:
                draft.update(legacy=True, batch_id=project.zep_batch_id, sent_through=len(chunks),
                             phase="processing")
            else:
                require((draft["graph_id"], draft["batch_id"], draft["operation_id"]) ==
                        (project.graph_id, project.zep_batch_id, project.zep_batch_operation_id))
        elif not draft.get("legacy"):
            require(draft["prior_graph_id"] == project.graph_id)
        recovery.verify_input(GraphBuilderService, draft, chunks, revision, project.graph_generation)
        builder = GraphBuilderService(api_key=Config.ZEP_API_KEY)
        if not draft["batch_id"] and (draft.get("legacy") or draft["phase"] == "creating_batch"):
            match = builder._find_batch_by_operation_id(draft["graph_id"], draft["operation_id"])
            require(match is not None and recovery.valid_id(match.batch_id), "Batch creation is unconfirmed")
            draft["batch_id"] = match.batch_id
            recovery.verify_summary(match, draft)
            if draft["phase"] == "creating_batch":
                draft["phase"] = "draft"
        if action == "verify":
            require(draft["batch_id"] is not None, "No confirmed batch. Review the saved operation")
            status, verified = recovery.inspect_batch(builder, draft)
            return jsonify(success=True, data=dict(generation=project.graph_generation,
                operation_id=draft["operation_id"], graph_id=draft["graph_id"], batch_id=draft["batch_id"],
                phase=status, verified=len(verified), expected=len(chunks),
                unconfirmed=draft["sent_through"] - len(verified), unsent=len(chunks) - draft["sent_through"],
                receipts=verified)), None
        if action == "build" or draft["batch_id"]:
            status, verified = recovery.inspect_batch(builder, draft)
            if status == "draft":
                require(action == "recover" and draft["phase"] in ("draft", "adding"),
                        "Processing is unconfirmed. The draft was retained")
                require(len(verified) == draft["sent_through"], "Outstanding submissions may still arrive")
        if action == "recover":
            require(draft["phase"] != "setting_ontology", "Ontology update is unconfirmed")
            draft["recovery_request"] = recovery.fingerprint(data)
    else:
        if project.graph_draft:
            _retain(project, draft=True)
        prior_generation = (draft or {}).get("prior_generation", project.graph_generation)
        project.chunk_size, project.chunk_overlap = size, overlap
        project.graph_generation += 1
        graph_id = "mirofish_" + uuid.uuid4().hex[:16]
        draft = recovery.new_draft(graph_id, GraphBuilderService.build_operation_id(graph_id, chunks),
                                   chunks, recovery.source_revision(project, text), project.graph_generation)
        draft["name"] = name
        draft["prior_generation"] = prior_generation
        draft["prior_graph_id"] = project.graph_id
    tasks = TaskManager()
    task_id = tasks.create_task("Graph build")
    project.graph_draft = draft
    project.graph_build_task_id = task_id
    project.status = ProjectStatus.GRAPH_BUILDING
    project.error = None
    if replacement:
        receipt.update(task_id=task_id, project_id=project_id, graph_id=draft["graph_id"],
                       batch_operation_id=draft["operation_id"], state="claimed")
        project.graph_actions.append(receipt)
    ProjectManager.save_project(project)
    locale = get_locale()
    if replacement:
        result = jsonify(success=True, data=dict(receipt, reused=False, draft_id=draft["graph_id"]))
    else:
        result = jsonify(success=True, data=dict(project_id=project_id, task_id=task_id, resumed=resume,
            generation=project.graph_generation, operation_id=draft["operation_id"], draft_id=draft["graph_id"],
            message=t("api.graphBuildStarted", taskId=task_id)))
    return result, lambda: _run_graph_build(project, tasks, chunks, locale)


def _run_graph_build(project, tasks, chunks, locale):
    set_locale(locale)
    project_id, task_id = project.project_id, project.graph_build_task_id
    draft = project.graph_draft
    graph_id = draft["graph_id"]
    generation = project.graph_generation
    saved_fingerprint = recovery.fingerprint(draft)

    def owned():
        current = ProjectManager.get_project(project_id)
        require(current is not None and current.project_id == project_id
                and current.graph_generation == generation and current.graph_build_task_id == task_id
                and current.status == ProjectStatus.GRAPH_BUILDING
                and current.graph_id == project.graph_id and current.graph_draft
                and current.graph_draft["operation_id"] == draft["operation_id"]
                and current.graph_draft["graph_id"] == graph_id
                and recovery.fingerprint(current.graph_draft) == saved_fingerprint,
                "Graph attempt is no longer current")
        return current

    def save():
        nonlocal saved_fingerprint
        current = owned()
        require(recovery.source_revision(current, ProjectManager.get_extracted_text(project_id))
                == draft["source_revision"], "The graph source has changed")
        current.graph_draft = draft
        ProjectManager.save_project(current)
        saved_fingerprint = recovery.fingerprint(draft)

    try:
        with ProjectManager.graph_owner(project_id):
            try:
                save()
                tasks.update_task(task_id, status=TaskStatus.PROCESSING, progress=5,
                                  message=t("progress.initGraphService"))
                builder = GraphBuilderService(api_key=Config.ZEP_API_KEY)
                if draft["phase"] == "planned":
                    draft["phase"] = "creating_graph"
                    save()
                    builder.create_graph(draft["name"], graph_id=graph_id)
                    draft["phase"] = "graph_created"
                    save()
                elif draft["phase"] == "creating_graph":
                    existing = call_zep_read_with_retry(lambda: builder.client.graph.get(graph_id),
                                                        operation_name="verify graph creation")
                    require(existing.graph_id == graph_id)
                    draft["phase"] = "graph_created"
                    save()
                if draft["phase"] == "graph_created":
                    draft["phase"] = "setting_ontology"
                    save()
                    builder.set_ontology(graph_id, project.ontology)
                    draft["phase"] = "initialized"
                    save()
                require(draft["phase"] != "setting_ontology", "Ontology update is unconfirmed")
                submission = builder.add_text_batches(
                    graph_id, chunks, draft=draft, save_draft=save,
                    # Retain a recoverable checkpoint even for small documents.
                    batch_size=min(350, (len(chunks) + 1) // 2),
                    progress_callback=lambda ratio: tasks.update_task(task_id, progress=15 + int(40 * ratio)))
                builder._wait_for_batch(submission, lambda msg, ratio: tasks.update_task(
                    task_id, message=msg, progress=55 + int(35 * ratio)))
                draft["phase"] = "verified"
                save()
                graph_data = builder.get_graph_data(graph_id)
                require(graph_data["graph_id"] == graph_id)
                prior = project.graph_id
                with graph_lifecycle_lock(prior) if prior else nullcontext():
                    if prior and prior != graph_id:
                        require(not _active_graph_consumers(prior), "Previous graph is still in use")
                    save()
                    current = owned()
                    if prior and prior != graph_id:
                        _retain(current)
                    current.graph_id = graph_id
                    current.zep_batch_id = draft["batch_id"]
                    current.zep_batch_operation_id = draft["operation_id"]
                    current.graph_receipt = draft
                    current.graph_draft = None
                    current.status = ProjectStatus.GRAPH_COMPLETED
                    current.error = None
                    for action in current.graph_actions:
                        if action["mode"] == "replace" and action["generation"] == generation:
                            action.update(state="completed", task_id=task_id)
                    ProjectManager.save_project(current)
                tasks.update_task(task_id, status=TaskStatus.COMPLETED,
                    message=t("progress.graphBuildComplete"), progress=100,
                    result=dict(project_id=project_id, graph_id=graph_id, node_count=graph_data["node_count"],
                                edge_count=graph_data["edge_count"], chunk_count=len(chunks),
                                zep_batch_id=submission.batch_id))
            except Exception:
                current = owned()
                current.status = ProjectStatus.FAILED
                current.error = "Graph build unconfirmed. Verify the retained operation before recovery."
                ProjectManager.save_project(current)
                raise
    except Exception:
        tasks.update_task(task_id, status=TaskStatus.FAILED, message="Graph operation requires verification",
                          error="Graph operation requires verification")


# ============== 任务查询接口 ==============

@graph_bp.route('/task/<task_id>', methods=['GET'])
def get_task(task_id: str):
    """
    查询任务状态
    """
    task = TaskManager().get_task(task_id)
    
    if not task:
        return jsonify({
            "success": False,
            "error": t('api.taskNotFound', id=task_id)
        }), 404
    
    return jsonify({
        "success": True,
        "data": task.to_dict()
    })


@graph_bp.route('/tasks', methods=['GET'])
def list_tasks():
    """
    列出所有任务
    """
    tasks = TaskManager().list_tasks()
    
    return jsonify({
        "success": True,
        "data": tasks,
        "count": len(tasks)
    })


# ============== 图谱数据接口 ==============

@graph_bp.route('/data/<graph_id>', methods=['GET'])
def get_graph_data(graph_id: str):
    """
    获取图谱数据（节点和边）
    """
    try:
        if not Config.ZEP_API_KEY:
            return jsonify({
                "success": False,
                "error": t('api.zepApiKeyMissing')
            }), 500
        
        builder = GraphBuilderService(api_key=Config.ZEP_API_KEY)
        graph_data = builder.get_graph_data(graph_id)
        
        return jsonify({
            "success": True,
            "data": graph_data
        })
        
    except InvalidResourcePath:
        raise
    except Exception as e:
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


@graph_bp.route('/delete/<graph_id>', methods=['DELETE'])
def delete_graph(graph_id: str):
    """
    删除Zep图谱
    """
    try:
        if not Config.ZEP_API_KEY:
            return jsonify({
                "success": False,
                "error": t('api.zepApiKeyMissing')
            }), 500
        
        projects = ProjectManager.find_projects_by_graph_id(graph_id)
        if not projects:
            return jsonify({
                "success": False,
                "error": "No local project references this graph"
            }), 404
        project_ids = sorted({project.project_id for project in projects})
        with ExitStack() as stack:
            for project_id in project_ids:
                stack.enter_context(_project_build_lock(project_id))
                stack.enter_context(ProjectManager.graph_owner(project_id))
            stack.enter_context(graph_lifecycle_lock(graph_id))

            # Re-read under all owning project locks so a concurrent build
            # claim cannot appear between validation and Cloud deletion.
            projects = ProjectManager.find_projects_by_graph_id(graph_id)
            require(sorted({p.project_id for p in projects}) == project_ids, "Graph ownership changed")
            if any(p.graph_draft or p.status == ProjectStatus.GRAPH_BUILDING or
                   (p.graph_id == graph_id and p.status == ProjectStatus.FAILED) for p in projects):
                return jsonify({
                    "success": False,
                    "error": t('api.graphBuilding')
                }), 409

            _delete_cloud_graph_if_present(graph_id)

            for project in projects:
                if project.graph_id == graph_id:
                    _retain(project)
                    _clear_project_graph_reference(project)
                    project.graph_generation += 1
                    project.status = (
                        ProjectStatus.ONTOLOGY_GENERATED
                        if project.ontology
                        else ProjectStatus.CREATED
                    )
                for entry in project.graph_history:
                    if entry["graph_id"] == graph_id:
                        entry["deleted"] = True
                ProjectManager.save_project(project)
        
        return jsonify({
            "success": True,
            "message": t('api.graphDeleted', id=graph_id)
        })
        
    except GraphInUseError as e:
        return jsonify({"success": False, "error": str(e)}), 409
    except (GraphConflict, BlockingIOError) as error:
        return _graph_conflict(error)
    except InvalidResourcePath:
        raise
    except Exception:
        return jsonify(success=False, error="Graph deletion is unconfirmed"), 503
