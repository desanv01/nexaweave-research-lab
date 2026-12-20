"""
项目上下文管理
用于在服务端持久化项目状态，避免前端在接口间传递大量数据
"""

import os
import json
import uuid
import shutil
import tempfile
from contextlib import contextmanager
from datetime import datetime
from typing import Dict, Any, List, Optional
from enum import Enum
from dataclasses import dataclass, field, asdict
from ..config import Config
from ..utils.safe_paths import InvalidResourcePath, ensure_directory, safe_path, validate_tree
from ..utils.upload_admission import UploadLimitError, UploadWriteError


class ProjectStatus(str, Enum):
    """项目状态"""
    CREATED = "created"              # 刚创建，文件已上传
    ONTOLOGY_GENERATED = "ontology_generated"  # 本体已生成
    GRAPH_BUILDING = "graph_building"    # 图谱构建中
    GRAPH_COMPLETED = "graph_completed"  # 图谱构建完成
    FAILED = "failed"                # 失败


@dataclass
class Project:
    """项目数据模型"""
    project_id: str
    name: str
    status: ProjectStatus
    created_at: str
    updated_at: str
    
    # 文件信息
    files: List[Dict[str, str]] = field(default_factory=list)  # [{filename, path, size}]
    total_text_length: int = 0
    
    # 本体信息（接口1生成后填充）
    ontology: Optional[Dict[str, Any]] = None
    analysis_summary: Optional[str] = None
    
    # 图谱信息（接口2完成后填充）
    graph_id: Optional[str] = None
    graph_build_task_id: Optional[str] = None
    zep_batch_id: Optional[str] = None
    zep_batch_operation_id: Optional[str] = None
    
    # 配置
    simulation_requirement: Optional[str] = None
    chunk_size: int = 500
    chunk_overlap: int = 50
    
    # 错误信息
    error: Optional[str] = None
    # Private recovery journal. Keep the inherited Project.to_dict snapshot
    # schema stable for the storage bridge.
    graph_generation: int = 0
    graph_draft: Optional[dict] = None
    graph_history: List[dict] = field(default_factory=list)
    graph_actions: List[dict] = field(default_factory=list)
    graph_receipt: Optional[dict] = None
    
    def to_dict(self) -> Dict[str, Any]:
        """转换为字典"""
        return {
            "project_id": self.project_id,
            "name": self.name,
            "status": self.status.value if isinstance(self.status, ProjectStatus) else self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "files": self.files,
            "total_text_length": self.total_text_length,
            "ontology": self.ontology,
            "analysis_summary": self.analysis_summary,
            "graph_id": self.graph_id,
            "graph_build_task_id": self.graph_build_task_id,
            "zep_batch_id": self.zep_batch_id,
            "zep_batch_operation_id": self.zep_batch_operation_id,
            "simulation_requirement": self.simulation_requirement,
            "chunk_size": self.chunk_size,
            "chunk_overlap": self.chunk_overlap,
            "error": self.error
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Project':
        """从字典创建"""
        status = data.get('status', 'created')
        if isinstance(status, str):
            status = ProjectStatus(status)
        
        return cls(
            project_id=data['project_id'],
            name=data.get('name', 'Unnamed Project'),
            status=status,
            created_at=data.get('created_at', ''),
            updated_at=data.get('updated_at', ''),
            files=data.get('files', []),
            total_text_length=data.get('total_text_length', 0),
            ontology=data.get('ontology'),
            analysis_summary=data.get('analysis_summary'),
            graph_id=data.get('graph_id'),
            graph_build_task_id=data.get('graph_build_task_id'),
            zep_batch_id=data.get('zep_batch_id'),
            zep_batch_operation_id=data.get('zep_batch_operation_id'),
            simulation_requirement=data.get('simulation_requirement'),
            chunk_size=data.get('chunk_size', 500),
            chunk_overlap=data.get('chunk_overlap', 50),
            error=data.get('error'),
            graph_generation=data.get('graph_generation', 0),
            graph_draft=data.get('graph_draft'),
            graph_history=data.get('graph_history', []),
            graph_actions=data.get('graph_actions', []),
            graph_receipt=data.get('graph_receipt'),
        )


class ProjectManager:
    """项目管理器 - 负责项目的持久化存储和检索"""
    
    # 项目存储根目录
    PROJECTS_DIR = os.path.join(Config.UPLOAD_FOLDER, 'projects')
    
    @classmethod
    def _ensure_projects_dir(cls):
        """确保项目目录存在"""
        os.makedirs(cls.PROJECTS_DIR, exist_ok=True)
    
    @classmethod
    def _get_project_dir(cls, project_id: str) -> str:
        """获取项目目录路径"""
        return safe_path(cls.PROJECTS_DIR, project_id)
    
    @classmethod
    def _get_project_meta_path(cls, project_id: str) -> str:
        """获取项目元数据文件路径"""
        return safe_path(cls.PROJECTS_DIR, project_id, 'project.json')
    
    @classmethod
    def _get_project_files_dir(cls, project_id: str) -> str:
        """获取项目文件存储目录"""
        return safe_path(cls.PROJECTS_DIR, project_id, 'files')
    
    @classmethod
    def _get_project_text_path(cls, project_id: str) -> str:
        """获取项目提取文本存储路径"""
        return safe_path(cls.PROJECTS_DIR, project_id, 'extracted_text.txt')
    
    @classmethod
    def create_project(cls, name: str = "Unnamed Project") -> Project:
        """
        创建新项目
        
        Args:
            name: 项目名称
            
        Returns:
            新创建的Project对象
        """
        cls._ensure_projects_dir()
        
        project_id = f"proj_{uuid.uuid4().hex[:12]}"
        now = datetime.now().isoformat()
        
        project = Project(
            project_id=project_id,
            name=name,
            status=ProjectStatus.CREATED,
            created_at=now,
            updated_at=now
        )
        
        # 创建项目目录结构
        project_dir = cls._get_project_dir(project_id)
        files_dir = cls._get_project_files_dir(project_id)
        ensure_directory(cls.PROJECTS_DIR, project_id)
        ensure_directory(cls.PROJECTS_DIR, project_id, 'files')
        
        # 保存项目元数据
        cls.save_project(project)
        
        return project
    
    @classmethod
    def save_project(cls, project: Project) -> None:
        """保存项目元数据"""
        project.updated_at = datetime.now().isoformat()
        meta_path = cls._get_project_meta_path(project.project_id)
        ensure_directory(cls.PROJECTS_DIR, project.project_id)
        meta_path = cls._get_project_meta_path(project.project_id)
        
        payload = project.to_dict()
        if (project.graph_generation or project.graph_draft or project.graph_history
                or project.graph_actions or project.graph_receipt):
            payload.update(graph_generation=project.graph_generation, graph_draft=project.graph_draft,
                           graph_history=project.graph_history, graph_actions=project.graph_actions,
                           graph_receipt=project.graph_receipt)
        # The attempt, high-water mark and graph references must change together.
        directory = os.path.dirname(meta_path)
        fd, temp = tempfile.mkstemp(dir=directory, prefix='graph-', suffix='.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(payload, f, ensure_ascii=False, allow_nan=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, meta_path)
            if os.name != 'nt':
                parent = os.open(directory, os.O_RDONLY)
                try:
                    os.fsync(parent)
                finally:
                    os.close(parent)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)

    @classmethod
    @contextmanager
    def graph_owner(cls, project_id: str):
        """One local writer, including across WSGI processes. Process exit releases ownership."""
        import hashlib
        cls._get_project_dir(project_id)
        ensure_directory(cls.PROJECTS_DIR, '_graph_locks')
        name = hashlib.sha256(os.path.normcase(project_id).encode()).hexdigest()
        path = safe_path(cls.PROJECTS_DIR, '_graph_locks', name + '.lock')
        with open(path, 'a+b') as lock:
            try:
                if os.name == 'nt':
                    import msvcrt
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise BlockingIOError('Project graph already has a writer') from None
            yield
    
    @classmethod
    def get_project(cls, project_id: str) -> Optional[Project]:
        """
        获取项目
        
        Args:
            project_id: 项目ID
            
        Returns:
            Project对象，如果不存在返回None
        """
        meta_path = cls._get_project_meta_path(project_id)
        
        if not os.path.exists(meta_path):
            return None
        
        with open(meta_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        
        if data.get('project_id') != project_id:
            raise InvalidResourcePath('Project identity mismatch')
        return Project.from_dict(data)
    
    @classmethod
    def list_projects(cls, limit: Optional[int] = 50) -> List[Project]:
        """
        列出所有项目
        
        Args:
            limit: 返回数量限制
            
        Returns:
            项目列表，按创建时间倒序
        """
        cls._ensure_projects_dir()
        
        projects = []
        for project_id in os.listdir(cls.PROJECTS_DIR):
            try:
                project = cls.get_project(project_id)
            except InvalidResourcePath:
                continue
            if project:
                projects.append(project)
        
        # 按创建时间倒序排序
        projects.sort(key=lambda p: p.created_at, reverse=True)
        
        return projects if limit is None else projects[:limit]

    @classmethod
    def find_projects_by_graph_id(cls, graph_id: str) -> List[Project]:
        """Return every persisted project that references a Cloud graph."""

        return [
            project
            for project in cls.list_projects(limit=None)
            if project.graph_id == graph_id
            or (project.graph_draft or {}).get('graph_id') == graph_id
            or any(item['graph_id'] == graph_id and not item.get('deleted') for item in project.graph_history)
        ]
    
    @classmethod
    def delete_project(cls, project_id: str) -> bool:
        """
        删除项目及其所有文件
        
        Args:
            project_id: 项目ID
            
        Returns:
            是否删除成功
        """
        project_dir = validate_tree(cls.PROJECTS_DIR, project_id)
        
        if not os.path.exists(project_dir):
            return False
        
        shutil.rmtree(project_dir)
        return True
    
    @classmethod
    def save_file_to_project(
        cls, project_id: str, file_storage, original_filename: str, *,
        max_bytes: int = 50 * 1024 * 1024,
    ) -> Dict[str, str]:
        """
        保存上传的文件到项目目录
        
        Args:
            project_id: 项目ID
            file_storage: Flask的FileStorage对象
            original_filename: 原始文件名
            
        Returns:
            文件信息字典 {filename, path, size}
        """
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError("max_bytes must be a positive integer")

        files_dir = cls._get_project_files_dir(project_id)
        
        # 生成安全的文件名
        ext = os.path.splitext(original_filename)[1].lower()
        if ext.lstrip('.') not in Config.ALLOWED_EXTENSIONS:
            raise InvalidResourcePath("Invalid resource path")
        safe_filename = f"{uuid.uuid4().hex[:8]}{ext}"
        file_path = safe_path(cls.PROJECTS_DIR, project_id, 'files', safe_filename)
        ensure_directory(cls.PROJECTS_DIR, project_id, 'files')
        file_path = safe_path(cls.PROJECTS_DIR, project_id, 'files', safe_filename)
        
        # Stream no more than max_bytes + 1, regardless of MIME or length headers.
        file_size = 0
        created = False
        try:
            with open(file_path, 'xb') as target:
                created = True
                while True:
                    chunk = file_storage.stream.read(min(64 * 1024, max_bytes - file_size + 1))
                    if not chunk:
                        break
                    if not isinstance(chunk, bytes):
                        raise UploadWriteError()
                    if len(chunk) > max_bytes - file_size:
                        raise UploadLimitError()
                    if target.write(chunk) != len(chunk):
                        raise UploadWriteError()
                    file_size += len(chunk)
        except BaseException as error:
            if created:
                try:
                    os.unlink(file_path)
                except OSError:
                    pass
            if isinstance(error, UploadLimitError):
                raise
            if isinstance(error, (KeyboardInterrupt, SystemExit, GeneratorExit)):
                raise
            raise UploadWriteError() from None
        
        return {
            "original_filename": original_filename,
            "saved_filename": safe_filename,
            "path": file_path,
            "size": file_size
        }
    
    @classmethod
    def save_extracted_text(cls, project_id: str, text: str) -> None:
        """保存提取的文本"""
        text_path = cls._get_project_text_path(project_id)
        ensure_directory(cls.PROJECTS_DIR, project_id)
        text_path = cls._get_project_text_path(project_id)
        with open(text_path, 'w', encoding='utf-8') as f:
            f.write(text)
    
    @classmethod
    def get_extracted_text(cls, project_id: str) -> Optional[str]:
        """获取提取的文本"""
        text_path = cls._get_project_text_path(project_id)
        
        if not os.path.exists(text_path):
            return None
        
        with open(text_path, 'r', encoding='utf-8') as f:
            return f.read()
    
    @classmethod
    def get_project_files(cls, project_id: str) -> List[str]:
        """获取项目的所有文件路径"""
        files_dir = cls._get_project_files_dir(project_id)
        
        if not os.path.exists(files_dir):
            return []
        
        paths = []
        for filename in os.listdir(files_dir):
            try:
                path = safe_path(cls.PROJECTS_DIR, project_id, 'files', filename)
            except InvalidResourcePath:
                continue
            if os.path.isfile(path):
                paths.append(path)
        return paths
