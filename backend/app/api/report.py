"""
Report API路由
提供模拟报告生成、获取、对话等接口
"""

import os
import traceback
import threading
from contextlib import nullcontext
from io import BytesIO
from hashlib import sha256
from flask import request, jsonify, send_file
from . import report_bp
from ..utils.safe_paths import InvalidResourcePath, validate_resource_id, safe_flat_report_path, safe_path


@report_bp.before_request
def _validate_storage_ids():
    route_values = request.view_args or {}
    values = [(key, value) for key, value in route_values.items()
              if key in {'report_id', 'simulation_id'}]
    body = request.get_json(silent=True)
    if isinstance(body, dict):
        values.extend((key, value) for key, value in body.items()
                      if key in {'report_id', 'simulation_id'})
    values.extend((key, value) for key, value in request.args.items()
                  if key in {'report_id', 'simulation_id'})
    try:
        if 'section_index' in route_values and not 1 <= route_values['section_index'] <= 999:
            raise InvalidResourcePath('Invalid resource path')
        for key, value in values:
            validate_resource_id(value)
            if key == 'report_id':
                for parts in ((), ('meta.json',), ('full_report.md',),
                              ('outline.json',), ('progress.json',),
                              ('agent_log.jsonl',), ('console_log.txt',)):
                    safe_path(ReportManager.REPORTS_DIR, value, *parts)
                safe_flat_report_path(ReportManager.REPORTS_DIR, value, '.json')
                safe_flat_report_path(ReportManager.REPORTS_DIR, value, '.md')
                if 'section_index' in route_values:
                    ReportManager._get_section_path(value, route_values['section_index'])
    except InvalidResourcePath:
        return jsonify({'success': False, 'error': 'Invalid resource path'}), 400


@report_bp.errorhandler(InvalidResourcePath)
def _invalid_storage_path(_error):
    return jsonify({'success': False, 'error': 'Invalid resource path'}), 400

from ..config import Config
from ..services.report_agent import ReportAgent, ReportManager, ReportStatus
from ..services.legacy_report_recovery import LegacyReports, ReportConflict, TurnRefused, digest
from ..services import legacy_project_spending
from ..utils.legacy_allowance import LegacyAllowanceError
from ..services.legacy_simulation_recovery import SimulationLedger
from ..services.simulation_manager import SimulationManager
from ..services.simulation_runner import SimulationRunner, RunnerStatus
from ..services.zep_graph_memory_updater import ZepGraphMemoryManager
from ..models.project import ProjectManager, ProjectStatus
from ..models.task import TaskManager, TaskStatus
from ..utils.logger import get_logger
from ..utils.locale import t, get_locale, set_locale
from ..utils.zep_lifecycle import (
    graph_lifecycle_lock,
    register_graph_reader,
    unregister_graph_reader,
)

logger = get_logger('nexaweave.api.report')


def _conflict(error):
    return jsonify(success=False, error=str(error)), 409


def _verify_run(data, ledger, state, project, run):
    generation = getattr(run, "generation", 0)
    instance = getattr(run, "run_instance", None)
    project_generation = getattr(project, "graph_generation", 0)
    # Only a pre-ledger simulation may be opened by older clients without a
    # generation. A newer reserved launch can precede its run_state.json.
    if (type(generation) is not int or generation < 0 or generation != ledger.generation()
            or getattr(run, "simulation_id", ledger.simulation_id) != ledger.simulation_id
            or getattr(state, "project_generation", None) not in (None, project_generation)):
        raise ReportConflict("Simulation changed. Check the current run before reporting.")
    if generation or instance or "expected_generation" in data or "expected_run_instance" in data:
        if (type(data.get("expected_generation")) is not int
                or data["expected_generation"] != generation
                or "expected_run_instance" not in data or data["expected_run_instance"] != instance):
            raise ReportConflict("Review the current simulation generation and run instance.")
    if generation or instance:
        start = ledger.lookup(kind="start")
        if (not start or not instance or start["run_instance"] != instance
                or start["simulation_id"] != ledger.simulation_id or start["generation"] != generation
                or start["project_id"] != state.project_id or start["graph_id"] != project.graph_id
                or start["project_generation"] != project_generation
                or start["work"] != run.runner_status.value):
            raise ReportConflict("The terminal run does not match its original launch.")
    return generation, instance, project_generation


def _receipt_response(receipt):
    completed = receipt["already_generated"]
    if completed:
        report = ReportManager.get_report(receipt["report_id"])
        if (report is None or report.status != ReportStatus.COMPLETED
                or not report.markdown_content or report.simulation_id != receipt["simulation_id"]):
            raise ReportConflict("Report publication is incomplete")
        receipt["message"] = t("api.reportAlreadyExists")
    elif receipt["status"] == "failed":
        receipt["message"] = t("api.reportGenerateFailed")
    elif receipt["status"] == "unknown":
        receipt["message"] = "Original worker status unknown"
    else:
        receipt["message"] = t("api.reportGenerateStarted")
    return jsonify(success=True, data=receipt)


# ============== 报告生成接口 ==============

@report_bp.route('/generate', methods=['POST'])
def generate_report():
    """
    生成模拟分析报告（异步任务）
    
    这是一个耗时操作，接口会立即返回task_id，
    使用 POST /api/report/generate/status 查询进度
    
    请求（JSON）：
        {
            "simulation_id": "sim_xxxx",    // 必填，模拟ID
            "expected_generation": 1,
            "expected_run_instance": "run_1",
            "force_regenerate": false,       // 重新生成时需提供 predecessor_report_id
            "operation_id": "request_1"      // 重试时沿用，主动重新生成时更换
        }
    
    返回：
        {
            "success": true,
            "data": {
                "simulation_id": "sim_xxxx",
                "task_id": "task_xxxx",
                "status": "generating",
                "message": "报告生成任务已启动"
            }
        }
    """
    try:
        data = request.get_json() or {}
        if not isinstance(data, dict):
            return jsonify(success=False, error="Invalid report request"), 400

        simulation_id = data.get('simulation_id')
        if not simulation_id:
            return jsonify({
                "success": False,
                "error": t('api.requireSimulationId')
            }), 400

        force_regenerate = data.get('force_regenerate', False)
        if not isinstance(force_regenerate, bool):
            return jsonify({
                "success": False,
                "error": "force_regenerate must be a JSON boolean",
            }), 400
        
        # 获取模拟信息
        manager = SimulationManager()
        state = manager.get_simulation(simulation_id)
        
        if not state:
            return jsonify({
                "success": False,
                "error": t('api.simulationNotFound', id=simulation_id)
            }), 404

        run_state = SimulationRunner.get_run_state(simulation_id)
        updater = ZepGraphMemoryManager.get_updater(simulation_id)
        active_statuses = {
            RunnerStatus.STARTING,
            RunnerStatus.RUNNING,
            RunnerStatus.PAUSED,
            RunnerStatus.STOPPING,
        }
        if updater is not None or (
            run_state is not None and run_state.runner_status in active_statuses
        ):
            return jsonify({
                "success": False,
                "error": (
                    "Simulation or Zep graph ingestion is still active; "
                    "wait for a terminal run status before generating a report"
                ),
                "ingestion_pending": updater is not None,
            }), 409
        successful_terminal_statuses = {
            RunnerStatus.COMPLETED,
            RunnerStatus.STOPPED,
        }
        if (
            run_state is None
            or run_state.runner_status not in successful_terminal_statuses
        ):
            return jsonify({
                "success": False,
                "error": (
                    "A successfully completed or stopped simulation is required "
                    "before generating a report"
                ),
            }), 409

        # 获取项目信息
        project = ProjectManager.get_project(state.project_id)
        if not project:
            return jsonify({
                "success": False,
                "error": t('api.projectNotFound', id=state.project_id)
            }), 404
        
        if project.status != ProjectStatus.GRAPH_COMPLETED:
            return jsonify({
                "success": False,
                "error": "The project graph must be completely built before reporting",
            }), 409

        graph_id = project.graph_id
        if not graph_id:
            return jsonify({
                "success": False,
                "error": t('api.missingGraphIdEnsure')
            }), 400
        if state.graph_id and state.graph_id != graph_id:
            return jsonify({
                "success": False,
                "error": (
                    "The simulation references an older graph; prepare it "
                    "again before generating a report"
                ),
            }), 409
        
        simulation_requirement = project.simulation_requirement
        if not simulation_requirement:
            return jsonify({
                "success": False,
                "error": t('api.missingSimRequirement')
            }), 400
        
        # Register the background report as a graph reader under the same lock
        # used by graph deletion and updater startup. A lock itself cannot be
        # acquired in this request thread and released by the worker, so the
        # durable reader registration is the cross-thread lease.
        ledger = SimulationLedger(Config.OASIS_SIMULATION_DATA_DIR, simulation_id)
        # Same ordering as start/prepare, including runs without memory updates.
        project_guard = (ProjectManager.graph_owner(state.project_id)
                         if os.path.isdir(ledger.directory) else nullcontext())
        with project_guard, graph_lifecycle_lock(graph_id):
            refreshed_state = manager.get_simulation(simulation_id)
            refreshed_project = (
                ProjectManager.get_project(refreshed_state.project_id)
                if refreshed_state
                else None
            )
            refreshed_run_state = SimulationRunner.get_run_state(simulation_id)
            refreshed_updater = ZepGraphMemoryManager.get_updater(simulation_id)
            if (
                refreshed_state is None
                or refreshed_project is None
                or refreshed_project.graph_id != graph_id
                or refreshed_project.status != ProjectStatus.GRAPH_COMPLETED
                or (
                    refreshed_state.graph_id
                    and refreshed_state.graph_id != graph_id
                )
            ):
                return jsonify({
                    "success": False,
                    "error": "The project graph changed while reporting was starting",
                }), 409
            if refreshed_updater is not None or (
                refreshed_run_state is not None
                and refreshed_run_state.runner_status in active_statuses
            ):
                return jsonify({
                    "success": False,
                    "error": (
                        "Simulation or Zep graph ingestion became active; "
                        "retry after it reaches a terminal state"
                    ),
                    "ingestion_pending": refreshed_updater is not None,
                }), 409
            if (
                refreshed_run_state is None
                or refreshed_run_state.runner_status
                not in successful_terminal_statuses
            ):
                return jsonify({
                    "success": False,
                    "error": (
                        "A successfully completed or stopped simulation is "
                        "required before generating a report"
                    ),
                }), 409

            if (refreshed_state.project_id != state.project_id or
                    refreshed_project.simulation_requirement != simulation_requirement):
                raise ReportConflict("The project changed while reporting was starting")
            generation, instance, project_generation = _verify_run(
                data, ledger, refreshed_state, refreshed_project, refreshed_run_state)
            current_locale = get_locale()
            plan = dict(simulation_id=simulation_id, project_id=state.project_id, graph_id=graph_id,
                        generation=generation, run_instance=instance, project_generation=project_generation,
                        requirement=simulation_requirement, locale=current_locale,
                        started_at=getattr(refreshed_run_state, "started_at", None),
                        completed_at=getattr(refreshed_run_state, "completed_at", None),
                        status=refreshed_run_state.runner_status.value)
            store = LegacyReports(ReportManager)
            task_manager = TaskManager()
            prior = None
            if generation == 0 and not instance and not store.status({"simulation_id": simulation_id}):
                prior = ReportManager.get_report_by_simulation(simulation_id)
            grant = legacy_project_spending.prepare(request, store, kind='report',
                project_id=state.project_id, graph_id=graph_id, operation_id=data.get('operation_id'),
                fingerprint=digest([plan, {**data, 'force_regenerate': force_regenerate, 'operation_id': None}]))
            receipt, owner = store.admit(
                data, plan, prior,
                lambda rid: task_manager.create_task(task_type="report_generate", metadata={
                    "simulation_id": simulation_id, "graph_id": graph_id, "report_id": rid
                }))
            if not owner:
                return _receipt_response(receipt)
            report_id, task_id = receipt["report_id"], receipt["task_id"]

            def local_authorized():
                current = SimulationManager().get_simulation(simulation_id)
                linked = ProjectManager.get_project(plan['project_id'])
                run = SimulationRunner.get_run_state(simulation_id)
                return bool(current and linked and run and current.project_id == linked.project_id == plan['project_id']
                    and linked.status == ProjectStatus.GRAPH_COMPLETED
                    and linked.graph_id == graph_id and current.graph_id in (None, graph_id)
                    and linked.simulation_requirement == simulation_requirement
                    and run.runner_status.value == plan['status']
                    and getattr(run, 'started_at', None) == plan['started_at']
                    and getattr(run, 'completed_at', None) == plan['completed_at']
                    and ZepGraphMemoryManager.get_updater(simulation_id) is None
                    and _verify_run(data, ledger, current, linked, run) == (generation, instance, project_generation))

            def run_generate():
                try:
                    set_locale(current_locale)
                    task_manager.update_task(
                        task_id,
                        status=TaskStatus.PROCESSING,
                        progress=0,
                        message=t('api.initReportAgent')
                    )

                    def publish(report):
                        if (report.report_id != report_id or
                                report.simulation_requirement != simulation_requirement):
                            raise ReportConflict("Different report returned by worker")
                        check()
                        store.seal(report, task_id)
                        store.recover(report_id)

                    def progress_callback(stage, progress, message):
                        task_manager.update_task(
                            task_id,
                            progress=progress,
                            message=f"[{stage}] {message}"
                        )

                    with legacy_project_spending.owned_agent(grant, store, report_id=report_id,
                            owner=task_id, local_authorized=local_authorized, agent_type=ReportAgent,
                            graph_id=graph_id, simulation_id=simulation_id,
                            simulation_requirement=simulation_requirement) as (agent, check):
                        agent.legacy_publish = publish
                        report = agent.generate_report(progress_callback=progress_callback, report_id=report_id)
                        # Also support adapters which return a final report directly.
                        if (report.status == ReportStatus.COMPLETED
                                and store.status({"task_id": task_id})["status"] == "generating"):
                            publish(report)
                    if report.status == ReportStatus.COMPLETED:
                        task_manager.complete_task(
                            task_id,
                            result={
                                "report_id": report.report_id,
                                "simulation_id": simulation_id,
                                "status": "completed"
                            }
                        )
                    else:
                        store.fail(report_id, task_id)
                        task_manager.fail_task(
                            task_id,
                            report.error or t('api.reportGenerateFailed')
                        )
                except Exception as e:
                    store.fail(report_id, task_id)
                    logger.error(f"报告生成失败: {str(e)}")
                    task_manager.fail_task(task_id, str(e))
                finally:
                    unregister_graph_reader(graph_id, report_id)

            try:
                register_graph_reader(graph_id, report_id)
                thread = threading.Thread(target=run_generate, daemon=True)
                thread.start()
            except Exception:
                unregister_graph_reader(graph_id, report_id)
                store.fail(report_id, task_id)
                raise
        
        return _receipt_response(receipt)

    except BlockingIOError:
        return _conflict("The project is changing. Check the current run before reporting.")
    except ReportConflict as error:
        return _conflict(error)
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"启动报告生成任务失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


@report_bp.route('/generate/status', methods=['POST'])
def get_generate_status():
    """
    查询报告生成任务进度
    
    请求（JSON）：
        {
            "operation_id": "request_1",    // 可选
            "report_id": "report_xxxx",     // 可选
            "task_id": "task_xxxx",         // 可选，generate返回的task_id
            "simulation_id": "sim_xxxx"     // 可选，模拟ID
        }
    
    返回：
        {
            "success": true,
            "data": {
                "task_id": "task_xxxx",
                "status": "processing|completed|failed",
                "progress": 45,
                "message": "..."
            }
        }
    """
    try:
        data = request.get_json() or {}
        if not isinstance(data, dict):
            return jsonify(success=False, error="Invalid report lookup"), 400

        task_id = data.get('task_id')
        simulation_id = data.get('simulation_id')
        store = LegacyReports(ReportManager)
        receipt = store.status(data)
        if receipt:
            if receipt["already_generated"]:
                receipt.update(progress=100, already_completed=True, result={
                    "simulation_id": receipt["simulation_id"], "report_id": receipt["report_id"],
                    "status": "completed"})
            elif receipt["status"] == "generating":
                task = TaskManager().get_task(receipt["task_id"])
                receipt.update(progress=task.progress if task else None,
                               status="processing" if task else "unknown")
            return _receipt_response(receipt)
        if (data.get("lookup_only") is True and set(data) == {
                "lookup_only", "simulation_id", "expected_generation", "expected_run_instance"}):
            return jsonify(success=True, data=None)
        if set(data) == {"report_id"}:
            existing = ReportManager.get_report(data["report_id"])
            if existing:
                return jsonify(success=True, data=dict(
                    report_id=existing.report_id, simulation_id=existing.simulation_id,
                    status=existing.status.value, already_generated=existing.status == ReportStatus.COMPLETED))
        if ("operation_id" in data or "report_id" in data or (task_id and simulation_id)
                or "expected_generation" in data or "expected_run_instance" in data):
            return jsonify(success=False, error="No matching report request"), 404
        
        # 如果提供了simulation_id，先检查是否已有完成的报告
        if simulation_id:
            existing_report = ReportManager.get_report_by_simulation(simulation_id)
            if existing_report and existing_report.status == ReportStatus.COMPLETED:
                return jsonify({
                    "success": True,
                    "data": {
                        "simulation_id": simulation_id,
                        "report_id": existing_report.report_id,
                        "status": "completed",
                        "progress": 100,
                        "message": t('api.reportGenerated'),
                        "already_completed": True
                    }
                })
        
        if not task_id:
            return jsonify({
                "success": False,
                "error": t('api.requireTaskOrSimId')
            }), 400
        
        task_manager = TaskManager()
        task = task_manager.get_task(task_id)
        
        if not task:
            return jsonify({
                "success": False,
                "error": t('api.taskNotFound', id=task_id)
            }), 404
        
        return jsonify({
            "success": True,
            "data": task.to_dict()
        })
        
    except ReportConflict as error:
        return _conflict(error)
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"查询任务状态失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e)
        }), 500


# ============== 报告获取接口 ==============

@report_bp.route('/<report_id>', methods=['GET'])
def get_report(report_id: str):
    """
    获取报告详情
    
    返回：
        {
            "success": true,
            "data": {
                "report_id": "report_xxxx",
                "simulation_id": "sim_xxxx",
                "status": "completed",
                "outline": {...},
                "markdown_content": "...",
                "created_at": "...",
                "completed_at": "..."
            }
        }
    """
    try:
        report = ReportManager.get_report(report_id)
        
        if not report:
            return jsonify({
                "success": False,
                "error": t('api.reportNotFound', id=report_id)
            }), 404
        
        result = report.to_dict()
        if request.args.get("include_chat") == "true" and report.status == ReportStatus.COMPLETED:
            result["chat_history"] = LegacyReports(ReportManager).history(report)
        return jsonify(success=True, data=result)
    except ReportConflict as error:
        return _conflict(error)
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"获取报告失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


@report_bp.route('/by-simulation/<simulation_id>', methods=['GET'])
def get_report_by_simulation(simulation_id: str):
    """
    根据模拟ID获取报告
    
    返回：
        {
            "success": true,
            "data": {
                "report_id": "report_xxxx",
                ...
            }
        }
    """
    try:
        report = ReportManager.get_report_by_simulation(simulation_id)
        
        if not report:
            return jsonify({
                "success": False,
                "error": t('api.noReportForSim', id=simulation_id),
                "has_report": False
            }), 404
        
        return jsonify({
            "success": True,
            "data": report.to_dict(),
            "has_report": True
        })
        
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"获取报告失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


@report_bp.route('/list', methods=['GET'])
def list_reports():
    """
    列出所有报告
    
    Query参数：
        simulation_id: 按模拟ID过滤（可选）
        limit: 返回数量限制（默认50）
    
    返回：
        {
            "success": true,
            "data": [...],
            "count": 10
        }
    """
    try:
        simulation_id = request.args.get('simulation_id')
        limit = request.args.get('limit', 50, type=int)
        
        reports = ReportManager.list_reports(
            simulation_id=simulation_id,
            limit=limit
        )
        
        return jsonify({
            "success": True,
            "data": [r.to_dict() for r in reports],
            "count": len(reports)
        })
        
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"列出报告失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


@report_bp.route('/<report_id>/download', methods=['GET'])
def download_report(report_id: str):
    """
    下载报告（Markdown格式）
    
    返回Markdown文件
    """
    try:
        report = ReportManager.get_report(report_id)
        
        if not report:
            return jsonify({
                "success": False,
                "error": t('api.reportNotFound', id=report_id)
            }), 404
        
        if report.status != ReportStatus.COMPLETED or not report.markdown_content.strip():
            raise ReportConflict("This report is not complete")
        content = report.markdown_content.encode("utf-8")
        return send_file(
            BytesIO(content),
            etag=sha256(content).hexdigest(),
            as_attachment=True,
            download_name=f"{report_id}.md"
        )

    except ReportConflict as error:
        return _conflict(error)
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"下载报告失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


@report_bp.route('/<report_id>', methods=['DELETE'])
def delete_report(report_id: str):
    """删除报告"""
    try:
        success = LegacyReports(ReportManager).delete(report_id)
        
        if not success:
            return jsonify({
                "success": False,
                "error": t('api.reportNotFound', id=report_id)
            }), 404
        
        return jsonify({
            "success": True,
            "message": t('api.reportDeleted', id=report_id)
        })
        
    except ReportConflict as error:
        return _conflict(error)
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"删除报告失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


# ============== Report Agent对话接口 ==============

@report_bp.route('/chat', methods=['POST'])
def chat_with_report_agent():
    """
    与Report Agent对话
    
    Report Agent可以在对话中自主调用检索工具来回答问题
    
    请求（JSON）：
        {
            "simulation_id": "sim_xxxx",        // 必填，模拟ID
            "report_id": "report_xxxx",     // 可选，指定历史报告
            "operation_id": "question_1",   // 可选，重试时沿用
            "position": 0,                  // 可选，前面已完成的对话轮数
            "message": "请解释一下舆情走向",    // 必填，用户消息
            "chat_history": [                   // 可选，对话历史
                {"role": "user", "content": "..."},
                {"role": "assistant", "content": "..."}
            ]
        }
    
    返回：
        {
            "success": true,
            "data": {
                "response": "Agent回复...",
                "tool_calls": [调用的工具列表],
                "sources": [信息来源]
            }
        }
    """
    try:
        data = request.get_json() or {}
        if not isinstance(data, dict):
            return jsonify(success=False, error="Invalid conversation request"), 400

        simulation_id = data.get('simulation_id')
        message = data.get('message')
        chat_history = data.get('chat_history', [])
        
        if not simulation_id:
            return jsonify({
                "success": False,
                "error": t('api.requireSimulationId')
            }), 400

        if not isinstance(message, str) or not message.strip():
            return jsonify({
                "success": False,
                "error": t('api.requireMessage')
            }), 400
        
        # 获取模拟和项目信息
        manager = SimulationManager()
        state = manager.get_simulation(simulation_id)
        
        if not state:
            return jsonify({
                "success": False,
                "error": t('api.simulationNotFound', id=simulation_id)
            }), 404

        project = ProjectManager.get_project(state.project_id)
        if not project:
            return jsonify({
                "success": False,
                "error": t('api.projectNotFound', id=state.project_id)
            }), 404
        
        graph_id = state.graph_id or project.graph_id
        if not graph_id:
            return jsonify({
                "success": False,
                "error": t('api.missingGraphId')
            }), 400
        
        simulation_requirement = project.simulation_requirement or ""
        
        if (not isinstance(chat_history, list)
                or any(not isinstance(item, dict) or set(item) != {"role", "content"}
                       or item["role"] not in ("user", "assistant")
                       or not isinstance(item["content"], str) for item in chat_history)
                or ("position" in data and (type(data["position"]) is not int or data["position"] < 0))):
            return jsonify(success=False, error="Invalid conversation history"), 400
        store = LegacyReports(ReportManager)
        with graph_lifecycle_lock(graph_id):
            report = (ReportManager.get_report(data["report_id"]) if "report_id" in data
                      else ReportManager.get_report_by_simulation(simulation_id))
            if (not report or report.status != ReportStatus.COMPLETED or not report.markdown_content
                    or report.simulation_id != simulation_id or report.graph_id != graph_id
                    or project.graph_id != graph_id or report.simulation_requirement != simulation_requirement):
                raise ReportConflict("Open the matching completed report to continue")
            locale = get_locale()
            report_plan = digest(report.to_dict())
            grant = legacy_project_spending.prepare(request, store, kind='chat',
                project_id=state.project_id, graph_id=graph_id, operation_id=data.get('operation_id'),
                fingerprint=digest([report_plan, locale, {**data, 'operation_id': None, 'chat_history': chat_history}]))
            key, attempt, result = store.claim_turn(data, report, locale)
            if attempt is not None:
                try:
                    register_graph_reader(graph_id, attempt)
                except Exception:
                    if type(grant) is dict:
                        store.record_turn_admission(key, report.report_id, attempt,
                                                    grant['fingerprint'], 'preflight_refused')
                        raise TurnRefused('preflight_refused') from None
                    raise
        if attempt is not None:
            try:
                def local_authorized():
                    simulation = SimulationManager().get_simulation(simulation_id)
                    linked = ProjectManager.get_project(state.project_id)
                    current = ReportManager.get_report(report.report_id)
                    return bool(simulation and linked and current
                        and simulation.project_id == linked.project_id == state.project_id
                        and linked.status == ProjectStatus.GRAPH_COMPLETED
                        and linked.graph_id == graph_id and simulation.graph_id in (None, graph_id)
                        and linked.graph_generation == project.graph_generation
                        and linked.simulation_requirement == simulation_requirement
                        and digest(current.to_dict()) == report_plan)

                with legacy_project_spending.owned_agent(grant, store, report_id=report.report_id,
                        owner=attempt, local_authorized=local_authorized, agent_type=ReportAgent,
                        graph_id=graph_id, simulation_id=simulation_id,
                        simulation_requirement=simulation_requirement) as (agent, check):
                    agent.legacy_parent = report
                    result = agent.chat(message=message, chat_history=chat_history)
                    current = ReportManager.get_report(report.report_id)
                    if not current or current.to_dict() != report.to_dict():
                        raise ReportConflict("Report changed while answering")
                    check()
                    result = store.answer(key, attempt, result)
            finally:
                unregister_graph_reader(graph_id, attempt)
        
        return jsonify({
            "success": True,
            "data": result
        })
        
    except TurnRefused as error:
        return jsonify(success=False, error=str(error), reason=error.reason, dispatched=False), 409
    except LegacyAllowanceError:
        return _conflict("Legacy generation is unavailable. Check the original operation.")
    except ReportConflict as error:
        return _conflict(error)
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"对话失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


# ============== 报告进度与分章节接口 ==============

@report_bp.route('/<report_id>/progress', methods=['GET'])
def get_report_progress(report_id: str):
    """
    获取报告生成进度（实时）
    
    返回：
        {
            "success": true,
            "data": {
                "status": "generating",
                "progress": 45,
                "message": "正在生成章节: 关键发现",
                "current_section": "关键发现",
                "completed_sections": ["执行摘要", "模拟背景"],
                "updated_at": "2025-12-09T..."
            }
        }
    """
    try:
        progress = ReportManager.get_progress(report_id)
        
        if not progress:
            return jsonify({
                "success": False,
                "error": t('api.reportProgressNotAvail', id=report_id)
            }), 404
        
        return jsonify({
            "success": True,
            "data": progress
        })
        
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"获取报告进度失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


@report_bp.route('/<report_id>/sections', methods=['GET'])
def get_report_sections(report_id: str):
    """
    获取已生成的章节列表（分章节输出）
    
    前端可以轮询此接口获取已生成的章节内容，无需等待整个报告完成
    
    返回：
        {
            "success": true,
            "data": {
                "report_id": "report_xxxx",
                "sections": [
                    {
                        "filename": "section_01.md",
                        "section_index": 1,
                        "content": "## 执行摘要\\n\\n..."
                    },
                    ...
                ],
                "total_sections": 3,
                "is_complete": false
            }
        }
    """
    try:
        report = ReportManager.get_report(report_id)
        sections = ReportManager.get_generated_sections(report_id)
        is_complete = report is not None and report.status == ReportStatus.COMPLETED
        
        return jsonify({
            "success": True,
            "data": {
                "report_id": report_id,
                "sections": sections,
                "total_sections": len(sections),
                "is_complete": is_complete
            }
        })
        
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"获取章节列表失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


@report_bp.route('/<report_id>/section/<int:section_index>', methods=['GET'])
def get_single_section(report_id: str, section_index: int):
    """
    获取单个章节内容
    
    返回：
        {
            "success": true,
            "data": {
                "filename": "section_01.md",
                "content": "## 执行摘要\\n\\n..."
            }
        }
    """
    try:
        LegacyReports(ReportManager).recover(report_id)
        section_path = ReportManager._get_section_path(report_id, section_index)
        
        if not os.path.exists(section_path):
            return jsonify({
                "success": False,
                "error": t('api.sectionNotFound', index=f"{section_index:02d}")
            }), 404
        
        with open(section_path, 'r', encoding='utf-8') as f:
            content = f.read()
        
        return jsonify({
            "success": True,
            "data": {
                "filename": f"section_{section_index:02d}.md",
                "section_index": section_index,
                "content": content
            }
        })
        
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"获取章节内容失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


# ============== 报告状态检查接口 ==============

@report_bp.route('/check/<simulation_id>', methods=['GET'])
def check_report_status(simulation_id: str):
    """
    检查模拟是否有报告，以及报告状态
    
    用于前端判断是否解锁Interview功能
    
    返回：
        {
            "success": true,
            "data": {
                "simulation_id": "sim_xxxx",
                "has_report": true,
                "report_status": "completed",
                "report_id": "report_xxxx",
                "interview_unlocked": true
            }
        }
    """
    try:
        report = ReportManager.get_report_by_simulation(simulation_id)
        
        has_report = report is not None
        report_status = report.status.value if report else None
        report_id = report.report_id if report else None
        
        # 只有报告完成后才解锁interview
        interview_unlocked = has_report and report.status == ReportStatus.COMPLETED
        
        return jsonify({
            "success": True,
            "data": {
                "simulation_id": simulation_id,
                "has_report": has_report,
                "report_status": report_status,
                "report_id": report_id,
                "interview_unlocked": interview_unlocked
            }
        })
        
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"检查报告状态失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


# ============== Agent 日志接口 ==============

@report_bp.route('/<report_id>/agent-log', methods=['GET'])
def get_agent_log(report_id: str):
    """
    获取 Report Agent 的详细执行日志
    
    实时获取报告生成过程中的每一步动作，包括：
    - 报告开始、规划开始/完成
    - 每个章节的开始、工具调用、LLM响应、完成
    - 报告完成或失败
    
    Query参数：
        from_line: 从第几行开始读取（可选，默认0，用于增量获取）
    
    返回：
        {
            "success": true,
            "data": {
                "logs": [
                    {
                        "timestamp": "2025-12-13T...",
                        "elapsed_seconds": 12.5,
                        "report_id": "report_xxxx",
                        "action": "tool_call",
                        "stage": "generating",
                        "section_title": "执行摘要",
                        "section_index": 1,
                        "details": {
                            "tool_name": "insight_forge",
                            "parameters": {...},
                            ...
                        }
                    },
                    ...
                ],
                "total_lines": 25,
                "from_line": 0,
                "has_more": false
            }
        }
    """
    try:
        from_line = request.args.get('from_line', 0, type=int)
        
        log_data = ReportManager.get_agent_log(report_id, from_line=from_line)
        
        return jsonify({
            "success": True,
            "data": log_data
        })
        
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"获取Agent日志失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


@report_bp.route('/<report_id>/agent-log/stream', methods=['GET'])
def stream_agent_log(report_id: str):
    """
    获取完整的 Agent 日志（一次性获取全部）
    
    返回：
        {
            "success": true,
            "data": {
                "logs": [...],
                "count": 25
            }
        }
    """
    try:
        logs = ReportManager.get_agent_log_stream(report_id)
        
        return jsonify({
            "success": True,
            "data": {
                "logs": logs,
                "count": len(logs)
            }
        })
        
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"获取Agent日志失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


# ============== 控制台日志接口 ==============

@report_bp.route('/<report_id>/console-log', methods=['GET'])
def get_console_log(report_id: str):
    """
    获取 Report Agent 的控制台输出日志
    
    实时获取报告生成过程中的控制台输出（INFO、WARNING等），
    这与 agent-log 接口返回的结构化 JSON 日志不同，
    是纯文本格式的控制台风格日志。
    
    Query参数：
        from_line: 从第几行开始读取（可选，默认0，用于增量获取）
    
    返回：
        {
            "success": true,
            "data": {
                "logs": [
                    "[19:46:14] INFO: 搜索完成: 找到 15 条相关事实",
                    "[19:46:14] INFO: 图谱搜索: graph_id=xxx, query=...",
                    ...
                ],
                "total_lines": 100,
                "from_line": 0,
                "has_more": false
            }
        }
    """
    try:
        from_line = request.args.get('from_line', 0, type=int)
        
        log_data = ReportManager.get_console_log(report_id, from_line=from_line)
        
        return jsonify({
            "success": True,
            "data": log_data
        })
        
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"获取控制台日志失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


@report_bp.route('/<report_id>/console-log/stream', methods=['GET'])
def stream_console_log(report_id: str):
    """
    获取完整的控制台日志（一次性获取全部）
    
    返回：
        {
            "success": true,
            "data": {
                "logs": [...],
                "count": 100
            }
        }
    """
    try:
        logs = ReportManager.get_console_log_stream(report_id)
        
        return jsonify({
            "success": True,
            "data": {
                "logs": logs,
                "count": len(logs)
            }
        })
        
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"获取控制台日志失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


# ============== 工具调用接口（供调试使用）==============

@report_bp.route('/tools/search', methods=['POST'])
def search_graph_tool():
    """
    图谱搜索工具接口（供调试使用）
    
    请求（JSON）：
        {
            "graph_id": "mirofish_xxxx",
            "query": "搜索查询",
            "limit": 10
        }
    """
    try:
        data = request.get_json() or {}
        
        graph_id = data.get('graph_id')
        query = data.get('query')
        limit = data.get('limit', 10)
        
        if not graph_id or not query:
            return jsonify({
                "success": False,
                "error": t('api.requireGraphIdAndQuery')
            }), 400
        
        from ..services.zep_tools import ZepToolsService
        
        tools = ZepToolsService()
        result = tools.search_graph(
            graph_id=graph_id,
            query=query,
            limit=limit
        )
        
        return jsonify({
            "success": True,
            "data": result.to_dict()
        })
        
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"图谱搜索失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500


@report_bp.route('/tools/statistics', methods=['POST'])
def get_graph_statistics_tool():
    """
    图谱统计工具接口（供调试使用）
    
    请求（JSON）：
        {
            "graph_id": "mirofish_xxxx"
        }
    """
    try:
        data = request.get_json() or {}
        
        graph_id = data.get('graph_id')
        
        if not graph_id:
            return jsonify({
                "success": False,
                "error": t('api.requireGraphId')
            }), 400
        
        from ..services.zep_tools import ZepToolsService
        
        tools = ZepToolsService()
        result = tools.get_graph_statistics(graph_id)
        
        return jsonify({
            "success": True,
            "data": result
        })
        
    except InvalidResourcePath:
        raise
    except Exception as e:
        logger.error(f"获取图谱统计失败: {str(e)}")
        return jsonify({
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }), 500
