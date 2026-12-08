# -*- coding: utf-8 -*-
"""VideoLingo 通用智能体资产包。

所有 Agent 资产（运行时、Skill、MCP、模型路由、人设、能力目录、指导文件、
用户数据）统一放在本目录；后端只保留薄协议层，不再在 ``backend/`` 下新增资产。

阶段 0 建立抽象与探测契约；阶段 1 完成资产归位；阶段 2 落地只读能力目录；
阶段 3 开启受控 invoke 网关与 ``vlf.*`` 工具；阶段 4 把 Pi 运行时装配到
``runtime/pi``（未装配时自动回退 ``thirdparty/pi``）。
"""
from .paths import agent_root, asset_root, project_root  # noqa: F401

__version__ = "0.1.0"
