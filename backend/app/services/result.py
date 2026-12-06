"""签名结果领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from typing import Any, Mapping

from app.services.base import BaseModuleService
from app.services.reverification import reverification_service


class ResultService(BaseModuleService):
    MODULE = "result"
    ENTITY = "签名结果"
    OPERATION_TERM = "结果确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["结果编号", "证书编号", "签名值", "签名时间", "验签状态", "负责人", "附注"]
    REQUIRED_FIELDS = ["结果编号", "签名值", "签名时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"结果确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def locate_reverification(self, filters: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """供补验员按证书、时间区间和验签结论定位原始签章。"""
        return reverification_service.search_locations(filters or {})
