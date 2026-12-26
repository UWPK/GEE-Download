"""
GEE 认证管理模块

提供 Google Earth Engine 多账户认证支持
"""

import os
import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


class GEEAuthManager:
    """GEE 认证管理器"""

    def __init__(self, config_path='config.json'):
        self.config_path = Path(config_path)
        if not self.config_path.is_absolute():
            self.config_path = Path(__file__).resolve().parent / self.config_path
        self.config = self._load_config()
        self.current_project = None

    def _load_config(self):
        """加载配置文件"""
        if not self.config_path.exists():
            return None
        try:
            with open(self.config_path, 'r', encoding='utf-8-sig') as f:
                return json.load(f)
        except (ValueError, OSError) as e:
            logger.warning(f"加载配置文件失败 {self.config_path}: {e}")
            return None

    def get_projects(self):
        """获取所有项目配置"""
        projects = self.config.get('gee_projects') if isinstance(self.config, dict) else None
        if not isinstance(projects, list):
            return []
        return [
            project for project in projects
            if isinstance(project, dict) and isinstance(project.get('project_id'), str)
            and project['project_id'].strip()
        ]

    def get_default_project(self):
        """获取默认项目"""
        env_project = os.environ.get('GEE_PROJECT')
        if env_project:
            return {'project_id': env_project, 'name': 'Environment'}
        projects = self.get_projects()
        for project in projects:
            if project.get('is_default', False):
                return project
        return projects[0] if projects else None

    def check_auth_status(self):
        """检查认证状态"""
        try:
            import ee

            ee.Number(1).getInfo()
            return True
        except Exception:
            return False

    def initialize(self, project=None):
        """
        初始化 GEE 连接

        Args:
            project: 项目配置(dict)、项目ID(str) 或 None(自动选择)

        Returns:
            tuple: (success: bool, project_info: dict)
        """
        self.current_project = None
        if project is None:
            project = self.get_default_project()
        elif isinstance(project, str):
            projects = self.get_projects()
            project = next((p for p in projects if p['project_id'] == project),
                          {'project_id': project, 'name': 'Custom'})

        project_id = project.get('project_id') if isinstance(project, dict) else None
        if not isinstance(project_id, str) or not project_id.strip():
            return False, None

        try:
            import ee

            ee.Initialize(project=project_id)
            if self.check_auth_status():
                self.current_project = project
                return True, project
            logger.warning(f"GEE 认证状态检查失败 (项目: {project_id})")
            return False, None
        except Exception as e:
            logger.error(f"GEE 初始化失败 (项目: {project_id}): {e}", exc_info=True)
            return False, None

    def get_current_project_info(self):
        """获取当前项目信息"""
        if not self.current_project:
            return None
        return {
            'name': self.current_project.get('name'),
            'project_id': self.current_project.get('project_id')
        }
