"""补验签章定位领域服务。

本模块实现题目中的“补验签章定位检索”和 R20/R21 补验编排：

* 按证书、签章时间区间、验签结论和结果编号定位原始签章；
* 同证书、同一分钟的不同结果编号必须保留为不同定位记录；
* 旧时间复核凭据与更正后取证凭据分别挂载到独立资格；
* 一个补验案件在任一时刻只能冻结一个实际采用的时间/凭据来源，不能混拼；
* 没有已确认来源时，时间戳补验只能保持待核，不能凭迟到文件直接签出；
* 案件生效后追加的另一轮证明不得回写或改写原案件的采用快照。

数据同时写入本服务自己的 SQLite 表（通过 ``app.store`` 的数据库连接），
并把定位/时间戳镜像到既有 ``result`` / ``timestamp`` 模块，方便原工作台联查。
"""
from __future__ import annotations

import copy
import json
from contextlib import closing
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from app.store import store

SH_TZ = timezone(timedelta(hours=8))

LOCATION_TABLE = "rv_location"
EVIDENCE_TABLE = "rv_evidence"
QUALIFICATION_TABLE = "rv_qualification"
CASE_TABLE = "rv_case"
TABLES = (LOCATION_TABLE, EVIDENCE_TABLE, QUALIFICATION_TABLE, CASE_TABLE)

APPROVED_WORDS = {"已批准", "批准", "已确认", "confirmed", "approved", "true", "yes"}
CONFIRMED_WORDS = {"已确认", "确认", "已核验", "核验通过", "confirmed", "verified", "true", "yes"}

CONCLUSION_ALIASES: dict[str, str] = {
    "验签通过": "验签通过",
    "验签成功": "验签通过",
    "签名有效": "验签通过",
    "有效": "验签通过",
    "通过": "验签通过",
    "valid": "验签通过",
    "pass": "验签通过",
    "passed": "验签通过",
    "ok": "验签通过",
    "verified": "验签通过",
    "验签失败": "验签失败",
    "验签不通过": "验签失败",
    "签名无效": "验签失败",
    "无效": "验签失败",
    "不通过": "验签失败",
    "fail": "验签失败",
    "failed": "验签失败",
    "invalid": "验签失败",
    "验签待核": "待核验",
    "待核验": "待核验",
    "待验签": "待核验",
    "待核": "待核验",
    "pending": "待核验",
    "unknown": "待核验",
}

QUALIFICATION_ALIASES: dict[str, str] = {
    "old_time_review": "old_time_review",
    "old-time-review": "old_time_review",
    "old_time": "old_time_review",
    "original_time_review": "old_time_review",
    "旧时间复核": "old_time_review",
    "原时间复核": "old_time_review",
    "原记录复核": "old_time_review",
    "旧时间": "old_time_review",
    "corrected_evidence": "corrected_evidence",
    "corrected-evidence": "corrected_evidence",
    "corrected_time": "corrected_evidence",
    "correction": "corrected_evidence",
    "更正后取证": "corrected_evidence",
    "更正后证明": "corrected_evidence",
    "更正取证": "corrected_evidence",
    "更正证明": "corrected_evidence",
    "更正时间": "corrected_evidence",
}

EVIDENCE_KIND_ALIASES: dict[str, str] = {
    "old_timestamp": "old_timestamp",
    "previous_timestamp": "old_timestamp",
    "original_timestamp": "old_timestamp",
    "old_time_timestamp": "old_timestamp",
    "旧时间戳": "old_timestamp",
    "先前时间戳凭据": "old_timestamp",
    "原时间戳凭据": "old_timestamp",
    "旧时间凭据": "old_timestamp",
    "corrected_timestamp": "corrected_timestamp",
    "new_timestamp": "corrected_timestamp",
    "late_timestamp": "corrected_timestamp",
    "new_credential": "corrected_timestamp",
    "更正后时间戳": "corrected_timestamp",
    "新补送凭据": "corrected_timestamp",
    "新时间戳": "corrected_timestamp",
    "correction_proof": "correction_proof",
    "correction": "correction_proof",
    "time_correction": "correction_proof",
    "更正证明": "correction_proof",
    "时间更正证明": "correction_proof",
    "correction_notice": "correction_proof",
    "late_proof": "late_proof",
    "late_delivery": "late_proof",
    "delayed_proof": "late_proof",
    "迟到证明": "late_proof",
    "延迟证明": "late_proof",
    "迟到文件": "late_proof",
    "another_round": "another_round",
    "new_round": "another_round",
    "round_proof": "another_round",
    "另一轮证明": "another_round",
    "新一轮证明": "another_round",
}

OLD_TIME_KINDS = {"old_timestamp"}
CORRECTED_TIME_KINDS = {"corrected_timestamp", "correction_proof", "late_proof"}


class ReverificationError(Exception):
    """业务规则错误；路由层按统一 ``{ok:false,message}`` 契约返回。"""

    def __init__(self, message: str, entry: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.entry = entry


class ReverificationNotFound(ReverificationError):
    """定位引用或案件不存在。"""


def now_text() -> str:
    return datetime.now(SH_TZ).isoformat(timespec="seconds")


def parse_time(value: Any, field_name: str = "时间") -> datetime | None:
    """解析常见 ISO/中文环境时间；无时区时按业务所在的 +08:00 处理。"""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value).strip()
        iso_text = text[:-1] + "+00:00" if text.endswith("Z") else text
        try:
            moment = datetime.fromisoformat(iso_text)
        except ValueError:
            moment = None
            for fmt in (
                "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d %H:%M",
                "%Y/%m/%d %H:%M:%S",
                "%Y/%m/%d %H:%M",
                "%Y-%m-%d",
                "%Y/%m/%d",
            ):
                try:
                    moment = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
            if moment is None:
                raise ReverificationError(f"{field_name}格式无法识别：{value}")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=SH_TZ)
    return moment.astimezone(SH_TZ)


def time_text(value: Any, field_name: str = "时间") -> str | None:
    moment = parse_time(value, field_name)
    return moment.isoformat(timespec="seconds") if moment else None


def truthy(value: Any, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    text = str(value).strip().casefold()
    if text in {"1", "true", "yes", "y", "是", "已确认", "确认", "approved", "confirmed"}:
        return True
    if text in {"0", "false", "no", "n", "否", "待核", "待确认"}:
        return False
    return default


def pick(data: Mapping[str, Any], names: tuple[str, ...], default: Any = None) -> Any:
    """按 snake_case、camelCase 和中文字段名兼容取值。"""
    for name in names:
        if name in data:
            value = data[name]
            if value is not None and value != "":
                return value
    return default


def norm_certificate(value: Any) -> str:
    return re_sub_space(str(value or "").strip().upper())


def re_sub_space(text: str) -> str:
    return "".join(text.split())


def normalize_conclusion(value: Any) -> str:
    if value is None or value == "":
        return "待核验"
    key = str(value).strip().casefold()
    return CONCLUSION_ALIASES.get(key, str(value).strip())


def normalize_qualification_type(value: Any) -> str:
    if value is None or value == "":
        return ""
    key = str(value).strip().casefold()
    return QUALIFICATION_ALIASES.get(key, str(value).strip())


def normalize_evidence_kind(value: Any) -> str:
    if value is None or value == "":
        return "credential"
    key = str(value).strip().casefold()
    return EVIDENCE_KIND_ALIASES.get(key, str(value).strip())


class RvRepository:
    """补验领域表的薄仓储；每次操作使用短连接，进程重启后数据仍在 SQLite。"""

    def __init__(self) -> None:
        self.init_schema()

    def connect(self):
        return store.connect()

    def init_schema(self) -> None:
        with closing(self.connect()) as db:
            for table in TABLES:
                db.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS {table} (
                        id INTEGER PRIMARY KEY,
                        business_key TEXT,
                        data TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
            db.commit()

    def list_records(self, table: str) -> list[dict[str, Any]]:
        with closing(self.connect()) as db:
            rows = db.execute(f"SELECT data FROM {table} ORDER BY id ASC").fetchall()
        return [json.loads(row[0]) for row in rows]

    def get_record(self, table: str, record_id: Any) -> dict[str, Any] | None:
        try:
            rid = int(record_id)
        except (TypeError, ValueError):
            return None
        with closing(self.connect()) as db:
            row = db.execute(f"SELECT data FROM {table} WHERE id=?", (rid,)).fetchone()
        return json.loads(row[0]) if row else None

    def insert(self, table: str, record: dict[str, Any]) -> dict[str, Any]:
        records = self.list_records(table)
        if not record.get("id"):
            record["id"] = max((int(item.get("id", 0)) for item in records), default=0) + 1
        return self.upsert(table, record)

    def upsert(self, table: str, record: dict[str, Any], business_key: str | None = None) -> dict[str, Any]:
        rid = int(record["id"])
        key_value = str(record.get(business_key) if business_key else rid)
        payload = json.dumps(record, ensure_ascii=False, default=str)
        with closing(self.connect()) as db:
            db.execute(
                f"""
                INSERT INTO {table}(id, business_key, data, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    business_key=excluded.business_key,
                    data=excluded.data,
                    updated_at=excluded.updated_at
                """,
                (rid, key_value, payload, now_text()),
            )
            db.commit()
        return record

    def delete_all(self, table: str) -> None:
        with closing(self.connect()) as db:
            db.execute(f"DELETE FROM {table}")
            db.commit()


class ReverificationService:
    """补验定位、资格、凭据、受理和复核编排。"""

    def __init__(self, repository: RvRepository | None = None) -> None:
        self.repo = repository or RvRepository()

    # ------------------------------------------------------------------
    # 通用输出与既有模块镜像
    # ------------------------------------------------------------------
    def reset(self) -> dict[str, Any]:
        for table in TABLES:
            self.repo.delete_all(table)
        return {"ok": True, "message": "补验领域数据已重置"}

    def present_location(self, loc: Mapping[str, Any]) -> dict[str, Any]:
        view = dict(loc)
        view.update(
            {
                "locationNo": loc.get("location_no"),
                "resultNo": loc.get("result_no"),
                "certificateNo": loc.get("certificate_no"),
                "signedAt": loc.get("signed_at"),
                "originalSignedAt": loc.get("original_signed_at"),
                "correctedSignedAt": loc.get("corrected_signed_at"),
                "verifyConclusion": loc.get("verify_conclusion"),
                "sourceConfirmed": bool(loc.get("source_confirmed")),
                "lookupCredential": loc.get("lookup_credential"),
                "roundId": loc.get("round_id"),
                "结果编号": loc.get("result_no"),
                "证书编号": loc.get("certificate_no"),
                "签章时间": loc.get("signed_at"),
                "原签章时间": loc.get("original_signed_at"),
                "更正后签章时间": loc.get("corrected_signed_at"),
                "验签结论": loc.get("verify_conclusion"),
                "来源已确认": bool(loc.get("source_confirmed")),
                "查找凭证": loc.get("lookup_credential"),
                "轮次": loc.get("round_id"),
            }
        )
        return view

    def present_evidence(self, evidence: Mapping[str, Any]) -> dict[str, Any]:
        view = dict(evidence)
        view.update(
            {
                "evidenceNo": evidence.get("evidence_no"),
                "resultNo": evidence.get("result_no"),
                "evidenceKind": evidence.get("kind"),
                "evidenceTime": evidence.get("evidence_time"),
                "deliveredAt": evidence.get("delivered_at"),
                "sourceConfirmed": bool(evidence.get("source_confirmed")),
                "qualificationType": evidence.get("qualification_type"),
                "凭证编号": evidence.get("evidence_no"),
                "凭据令牌": evidence.get("credential"),
                "证明时间": evidence.get("evidence_time"),
                "来源已确认": bool(evidence.get("source_confirmed")),
            }
        )
        return view

    def _upsert_module_row(
        self,
        module: str,
        key_field: str,
        key_value: Any,
        values: dict[str, Any],
        status: str,
        *,
        pending: bool | None = None,
        abnormal: bool = False,
    ) -> dict[str, Any]:
        with store.edit(module):
            # Store.edit 本身不 yield 记录；事务激活后通过 store.rows 取得可变列表。
            rows = store.rows(module)
            row = next((item for item in rows if str(item.get(key_field)) == str(key_value)), None)
            if row is None:
                next_id = max((int(item.get("id", 0)) for item in rows), default=0) + 1
                row = {
                    "id": next_id,
                    "status": status,
                    "pending": pending if pending is not None else status not in ("已确认",),
                    "abnormal": abnormal,
                }
                row.update(values)
                rows.append(row)
            else:
                row.update(values)
                if "status" not in row or not row.get("status"):
                    row["status"] = status
                row["pending"] = pending if pending is not None else row.get("pending", status not in ("已确认",))
                row["abnormal"] = abnormal or bool(row.get("abnormal"))
            return row

    def _upsert_result_mirror(self, loc: Mapping[str, Any]) -> None:
        self._upsert_module_row(
            "result",
            "结果编号",
            loc["result_no"],
            {
                "结果编号": loc["result_no"],
                "证书编号": loc.get("certificate_no", ""),
                "签名值": loc.get("signature_value", ""),
                "签名时间": loc.get("signed_at", ""),
                "验签状态": loc.get("verify_conclusion", "待核验"),
                "负责人": loc.get("owner", "补验定位"),
                "附注": loc.get("note")
                or f"补验签章定位；查找凭证 {loc.get('lookup_credential', '')}",
                "lookup_credential": loc.get("lookup_credential"),
                "round_id": loc.get("round_id"),
                "original_signed_at": loc.get("original_signed_at"),
                "corrected_signed_at": loc.get("corrected_signed_at"),
                "time_corrected": bool(loc.get("time_corrected")),
                "source_confirmed": bool(loc.get("source_confirmed")),
            },
            "已确认" if loc.get("source_confirmed") else "待确认",
            pending=not bool(loc.get("source_confirmed")),
        )

    def _upsert_timestamp_mirror(
        self,
        *,
        number: str,
        signed_time: str | None,
        token: str,
        conclusion: str,
        owner: str,
        note: str,
        status: str = "已确认",
        extra: dict[str, Any] | None = None,
    ) -> None:
        values: dict[str, Any] = {
            "时间戳编号": number,
            "签章时间": signed_time or "",
            "时间戳令牌": token,
            "验证状态": conclusion,
            "负责人": owner or "时间戳服务",
            "附注": note,
        }
        if extra:
            values.update(extra)
        self._upsert_module_row(
            "timestamp",
            "时间戳编号",
            number,
            values,
            status,
            pending=status != "已确认",
        )

    # ------------------------------------------------------------------
    # 签章定位检索
    # ------------------------------------------------------------------
    def _location_by_result(self, result_no: str) -> dict[str, Any] | None:
        wanted = result_no.strip().casefold()
        return next(
            (
                row
                for row in self.repo.list_records(LOCATION_TABLE)
                if str(row.get("result_no", "")).strip().casefold() == wanted
            ),
            None,
        )

    def _location_by_id(self, location_id: Any) -> dict[str, Any] | None:
        return self.repo.get_record(LOCATION_TABLE, location_id)

    def _generic_result_locations(self) -> list[dict[str, Any]]:
        """把既有 ``result`` 模块中的签名结果投影为定位记录。

        专用补验定位表中已有的结果编号优先，避免与镜像记录重复；同一结果编号在
        通用结果表中出现多条时保留最新一条。这样无论验收脚本走新补验接口还是
        原有 ``/api/result`` 登记链路，都能被证书/时间/结论检索到。
        """
        rv_numbers = {
            str(row.get("result_no", "")).strip().casefold()
            for row in self.repo.list_records(LOCATION_TABLE)
        }
        projections: dict[str, dict[str, Any]] = {}
        for row in store.rows("result"):
            result_no = str(row.get("结果编号") or row.get("result_no") or "").strip()
            if not result_no or result_no.casefold() in rv_numbers:
                continue
            try:
                signed_at = time_text(row.get("签名时间") or row.get("signed_at"), "签名时间")
            except ReverificationError:
                continue
            if not signed_at:
                continue
            conclusion = normalize_conclusion(row.get("验签状态") or row.get("verify_conclusion"))
            result_status = str(row.get("status") or "")
            source_confirmed = (
                truthy(row.get("source_confirmed"), default=False)
                or result_status == "已确认"
                or str(row.get("验签状态", "")).strip() in CONFIRMED_WORDS
                or conclusion == "验签通过"
            )
            key = result_no.casefold()
            projections[key] = {
                "id": f"result-{row.get('id')}",
                "location_no": f"LOC-RESULT-{result_no}",
                "result_no": result_no,
                "certificate_no": str(row.get("证书编号") or row.get("certificate_no") or "").strip(),
                "signature_value": str(row.get("签名值") or ""),
                "signed_at": signed_at,
                "original_signed_at": None,
                "corrected_signed_at": signed_at if truthy(row.get("time_corrected"), False) else None,
                "time_corrected": truthy(row.get("time_corrected"), False),
                "correction_reason": str(row.get("correction_reason") or ""),
                "verify_conclusion": conclusion,
                "source_confirmed": bool(source_confirmed),
                "source_status": result_status or ("已确认" if source_confirmed else "待核验"),
                "round_id": str(row.get("round_id") or "ROUND-RESULT"),
                "lookup_credential": str(row.get("lookup_credential") or f"BV-LOOKUP-{result_no}"),
                "owner": str(row.get("负责人") or ""),
                "note": str(row.get("附注") or ""),
                "time_versions": [{"basis": "effective", "label": "签名时间", "time": signed_at}],
                "created_at": now_text(),
                "updated_at": now_text(),
                "_source": "generic-result",
                "_generic_result_id": row.get("id"),
            }
        return list(projections.values())

    def get_location_by_ref(self, ref: Any) -> dict[str, Any]:
        if ref is None or str(ref).strip() == "":
            raise ReverificationNotFound("缺少补验定位引用（结果编号或查找凭证）")
        text = str(ref).strip()
        rows = self.repo.list_records(LOCATION_TABLE)
        if text.isdigit():
            row = self.repo.get_record(LOCATION_TABLE, int(text))
            if row:
                return row
        for row in rows:
            if str(row.get("result_no", "")).strip().casefold() == text.casefold():
                return row
        for row in rows:
            if text == row.get("lookup_credential") or text == row.get("location_no"):
                return row

        for projection in self._generic_result_locations():
            generic_id = str(projection.get("_generic_result_id", ""))
            if (
                text.casefold() == str(projection.get("result_no", "")).casefold()
                or text == projection.get("lookup_credential")
                or text == projection.get("location_no")
                or (text.isdigit() and text == generic_id)
            ):
                return projection
        raise ReverificationNotFound(f"找不到补验定位：{text}")

    def create_location(self, values: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(values)
        result_no = str(
            pick(data, ("result_no", "resultNo", "result_number", "结果编号"), default="")
        ).strip()
        if not result_no:
            raise ReverificationError("缺少结果编号")
        certificate_no = str(
            pick(
                data,
                ("certificate_no", "certificateNo", "certificate", "cert", "证书编号", "证书"),
                default="",
            )
        ).strip()
        if not certificate_no:
            raise ReverificationError("缺少证书编号，无法按证书定位补验签章")
        signed_dt = parse_time(
            pick(
                data,
                ("signed_at", "signedAt", "signature_time", "签章时间", "签名时间", "签署时间"),
            ),
            "签章时间",
        )
        if signed_dt is None:
            raise ReverificationError("缺少签章时间")

        if self._location_by_result(result_no):
            raise ReverificationError(f"结果编号 {result_no} 的定位记录已存在；同编号不能重复登记")

        original_dt = parse_time(
            pick(
                data,
                (
                    "original_signed_at",
                    "old_signed_at",
                    "recorded_signed_at",
                    "previous_signed_at",
                    "original_time",
                    "更正前签章时间",
                    "旧签章时间",
                    "原签章时间",
                ),
            ),
            "原签章时间",
        )
        corrected_dt = parse_time(
            pick(
                data,
                (
                    "corrected_signed_at",
                    "corrected_at",
                    "corrected_time",
                    "corrected_sign_time",
                    "更正后签章时间",
                    "更正后时间",
                    "更正时间",
                ),
            ),
            "更正后签章时间",
        )
        if corrected_dt is not None:
            signed_dt = corrected_dt

        explicit_corrected = truthy(
            pick(data, ("time_corrected", "corrected", "is_corrected", "已更正", "时间已更正")),
            default=False,
        )
        time_corrected = bool(explicit_corrected or corrected_dt is not None)
        signed_at = signed_dt.isoformat(timespec="seconds")
        original_signed_at = original_dt.isoformat(timespec="seconds") if original_dt else None
        corrected_signed_at = signed_at if time_corrected else None

        source_status = str(pick(data, ("source_status", "来源状态", "sourceState"), default="") or "")
        source_confirmed = truthy(
            pick(
                data,
                ("source_confirmed", "confirmed_source", "sourceConfirmed", "来源已确认", "来源确认"),
                default=False,
            ),
            default=False,
        ) or source_status.strip() in CONFIRMED_WORDS

        lookup_credential = str(
            pick(
                data,
                ("lookup_credential", "lookup_token", "lookupCredential", "lookupToken", "查找凭证"),
                default=f"BV-LOOKUP-{result_no}",
            )
        ).strip()
        round_id = str(
            pick(data, ("round_id", "round_no", "round", "roundId", "轮次", "轮次编号"), default="ROUND-DEFAULT")
        ).strip()

        time_versions: list[dict[str, Any]] = []
        if original_signed_at:
            time_versions.append(
                {
                    "basis": "original_recorded",
                    "label": "更正前/原记录签章时间",
                    "time": original_signed_at,
                }
            )
        time_versions.append(
            {
                "basis": "corrected" if time_corrected else "effective",
                "label": "更正后真实签章时间" if time_corrected else "签章时间",
                "time": signed_at,
            }
        )

        timestamp = now_text()
        record: dict[str, Any] = {
            "location_no": str(pick(data, ("location_no", "locationNo", "定位编号"), default=f"LOC-{result_no}")),
            "result_no": result_no,
            "certificate_no": certificate_no,
            "certificate_subject": str(pick(data, ("certificate_subject", "证书主题", "证书名称"), default="")),
            "signature_value": str(pick(data, ("signature_value", "signatureValue", "签名值"), default="")),
            "signed_at": signed_at,
            "original_signed_at": original_signed_at,
            "recorded_signed_at": original_signed_at,
            "corrected_signed_at": corrected_signed_at,
            "time_corrected": time_corrected,
            "correction_reason": str(pick(data, ("correction_reason", "更正原因"), default="")),
            "verify_conclusion": normalize_conclusion(
                pick(data, ("verify_conclusion", "verify_status", "verification_result", "验签结论", "验签状态", "验证结论"))
            ),
            "source_confirmed": source_confirmed,
            "source_status": source_status or ("已确认" if source_confirmed else "待核验"),
            "round_id": round_id,
            "lookup_credential": lookup_credential,
            "owner": str(pick(data, ("owner", "负责人", "补验员"), default="补验员")),
            "note": str(pick(data, ("note", "remark", "附注"), default="")),
            "time_versions": time_versions,
            "created_at": timestamp,
            "updated_at": timestamp,
            "events": [
                {
                    "at": timestamp,
                    "type": "location_registered",
                    "message": f"登记结果 {result_no} 在证书 {certificate_no} 下的补验签章定位",
                }
            ],
        }
        saved = self.repo.insert(LOCATION_TABLE, record)
        self._upsert_result_mirror(saved)
        return self.present_location(saved)

    def correct_location_time(self, ref: Any, values: Mapping[str, Any]) -> dict[str, Any]:
        loc = self.get_location_by_ref(ref)
        data = dict(values)
        new_dt = parse_time(
            pick(
                data,
                ("new_signed_at", "corrected_signed_at", "new_time", "corrected_time", "更正后时间", "新签章时间"),
            ),
            "更正后的签章时间",
        )
        if new_dt is None:
            raise ReverificationError("缺少更正后的签章时间")
        new_time = new_dt.isoformat(timespec="seconds")
        current_time = loc.get("signed_at")
        original_time = loc.get("original_signed_at") or current_time
        timestamp = now_text()

        if not loc.get("time_corrected"):
            loc["original_signed_at"] = original_time
            loc.setdefault("time_versions", []).insert(
                0,
                {"basis": "original_recorded", "label": "更正前原记录签章时间", "time": current_time},
            )
        loc["signed_at"] = new_time
        loc["corrected_signed_at"] = new_time
        loc["time_corrected"] = True
        loc["corrected_at"] = timestamp
        loc["correction_reason"] = str(pick(data, ("reason", "correction_reason", "更正原因"), default="旧签章时间被更正"))
        loc["updated_at"] = timestamp
        loc.setdefault("time_versions", []).append(
            {"basis": "corrected", "label": "更正后真实签章时间", "time": new_time}
        )
        loc.setdefault("events", []).append(
            {
                "at": timestamp,
                "type": "time_corrected",
                "message": f"R{loc['result_no'].lstrip('R')} 签章时间由 {current_time} 更正为 {new_time}，旧时间保留可复核",
                "actor": pick(data, ("actor", "operator", "操作人"), default="管理员"),
            }
        )
        self.repo.upsert(LOCATION_TABLE, loc)
        self._upsert_result_mirror(loc)
        return self.present_location(loc)

    def search_locations(self, params: Mapping[str, Any]) -> dict[str, Any]:
        def value(*names: str) -> Any:
            return pick(params, names)

        try:
            page = max(1, int(value("page", "pageNo") or 1))
            size = min(200, max(1, int(value("size", "pageSize") or 20)))
        except (TypeError, ValueError):
            raise ReverificationError("分页参数必须是整数")

        start_dt = parse_time(
            value("start_time", "start", "start_at", "startAt", "time_from", "date_from", "begin_time", "签章时间起", "开始时间"),
            "区间开始时间",
        )
        end_dt = parse_time(
            value("end_time", "end", "end_at", "endAt", "time_to", "date_to", "finish_time", "签章时间止", "结束时间"),
            "区间结束时间",
        )
        time_field = str(value("time_field", "time_basis", "时间字段") or "any").strip().casefold()
        certificate = value(
            "certificate_no", "certificateNo", "certificate", "cert", "证书编号", "证书"
        )
        conclusion = value(
            "verify_conclusion", "verify_status", "verification_result", "conclusion", "验签结论", "验签状态"
        )
        result_no = value("result_no", "result_number", "resultNo", "结果编号")
        round_id = value("round_id", "round_no", "round", "roundId", "轮次")
        source_confirmed = value("source_confirmed", "sourceConfirmed", "来源已确认")
        keyword = value("keyword", "q", "关键字")

        # 专用定位记录与既有签名结果投影合并；同一结果编号以专用记录为准。
        rows = [
            *self.repo.list_records(LOCATION_TABLE),
            *self._generic_result_locations(),
        ]

        if certificate:
            wanted_cert = norm_certificate(certificate)
            rows = [row for row in rows if wanted_cert in norm_certificate(row.get("certificate_no"))]

        if result_no:
            wanted_result = str(result_no).strip().casefold()
            rows = [
                row
                for row in rows
                if wanted_result == str(row.get("result_no", "")).strip().casefold()
                or wanted_result == str(row.get("lookup_credential", "")).strip().casefold()
            ]

        if conclusion:
            wanted_conclusion = normalize_conclusion(conclusion)
            raw_conclusion = str(conclusion).strip().casefold()
            rows = [
                row
                for row in rows
                if normalize_conclusion(row.get("verify_conclusion")) == wanted_conclusion
                or raw_conclusion in str(row.get("verify_conclusion", "")).casefold()
                or raw_conclusion in str(row.get("verify_status", "")).casefold()
            ]

        if round_id:
            wanted_round = str(round_id).strip().casefold()
            rows = [row for row in rows if wanted_round in str(row.get("round_id", "")).casefold()]

        if source_confirmed is not None and source_confirmed != "":
            wanted_source = truthy(source_confirmed)
            rows = [row for row in rows if bool(row.get("source_confirmed")) == wanted_source]

        if keyword:
            needle = str(keyword).casefold()
            rows = [
                row
                for row in rows
                if needle in json.dumps(row, ensure_ascii=False).casefold()
            ]

        if start_dt is not None or end_dt is not None:
            def within_range(row: dict[str, Any]) -> bool:
                candidates: list[datetime] = []
                current = parse_time(row.get("signed_at"), "签章时间")
                corrected = parse_time(row.get("corrected_signed_at"), "更正时间")
                original = parse_time(row.get("original_signed_at") or row.get("recorded_signed_at"), "原签章时间")

                if time_field in ("original", "old", "recorded", "original_recorded"):
                    if original:
                        candidates.append(original)
                    for version in row.get("time_versions", []):
                        if version.get("basis") in ("original_recorded", "previous_effective"):
                            moment = parse_time(version.get("time"), "版本时间")
                            if moment:
                                candidates.append(moment)
                elif time_field in ("current", "corrected", "effective"):
                    if current:
                        candidates.append(current)
                    if corrected:
                        candidates.append(corrected)
                else:
                    if current:
                        candidates.append(current)
                    if corrected:
                        candidates.append(corrected)
                    if original:
                        candidates.append(original)
                    for version in row.get("time_versions", []):
                        moment = parse_time(version.get("time"), "版本时间")
                        if moment:
                            candidates.append(moment)

                for moment in candidates:
                    if start_dt and moment < start_dt:
                        continue
                    if end_dt and moment > end_dt:
                        continue
                    return True
                return False

            rows = [row for row in rows if within_range(row)]

        far_future = datetime(2999, 1, 1, tzinfo=SH_TZ)
        rows.sort(
            key=lambda row: (
                parse_time(row.get("signed_at"), "签章时间") or far_future,
                str(row.get("result_no", "")),
                int(row["id"]) if isinstance(row.get("id"), int) else 0,
            )
        )

        total = len(rows)
        start = (page - 1) * size
        page_rows = rows[start : start + size]
        return {
            "items": [self.present_location(row) for row in page_rows],
            "total": total,
            "page": page,
            "size": size,
            "filters": {
                "certificate_no": certificate or "",
                "start_time": start_dt.isoformat(timespec="seconds") if start_dt else "",
                "end_time": end_dt.isoformat(timespec="seconds") if end_dt else "",
                "verify_conclusion": normalize_conclusion(conclusion) if conclusion else "",
                "result_no": result_no or "",
                "time_field": time_field,
            },
        }

    # ------------------------------------------------------------------
    # 时间戳凭据 / 迟到证明
    # ------------------------------------------------------------------
    def _get_evidence_ref(self, ref: Any) -> dict[str, Any]:
        if ref is None or str(ref).strip() == "":
            raise ReverificationNotFound("缺少时间凭据编号")
        text = str(ref).strip()
        rows = self.repo.list_records(EVIDENCE_TABLE)
        if text.isdigit():
            row = self.repo.get_record(EVIDENCE_TABLE, int(text))
            if row:
                return row
        for row in rows:
            if text.casefold() in {
                str(row.get("evidence_no", "")).casefold(),
                str(row.get("credential", "")).casefold(),
            }:
                return row
        raise ReverificationNotFound(f"找不到时间凭据或证明：{text}")

    def list_evidence(self, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        rows = self.repo.list_records(EVIDENCE_TABLE)
        result_no = pick(params, ("result_no", "resultNo", "结果编号"))
        if result_no:
            wanted = str(result_no).strip().casefold()
            rows = [row for row in rows if wanted == str(row.get("result_no", "")).casefold()]
        status = pick(params, ("status", "验证状态"))
        if status:
            rows = [row for row in rows if str(row.get("status", "")).casefold() == str(status).strip().casefold()]
        total = len(rows)
        return {"items": [self.present_evidence(row) for row in rows], "total": total}

    def create_evidence(self, values: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(values)
        result_no = str(pick(data, ("result_no", "resultNo", "结果编号"), default="")).strip()
        if not result_no:
            raise ReverificationError("凭据必须关联结果编号")
        if not self._location_by_result(result_no):
            raise ReverificationError(f"结果 {result_no} 尚未建立补验定位，不能登记凭据")

        kind = normalize_evidence_kind(pick(data, ("kind", "evidence_kind", "type", "凭据类型", "证明类型"), default="credential"))
        evidence_dt = parse_time(
            pick(data, ("evidence_time", "certified_time", "time", "signed_at", "证明时间", "签章时间", "凭据时间")),
            "凭据时间",
        )
        delivered_dt = parse_time(
            pick(data, ("delivered_at", "delivered_time", "received_at", "送达时间", "补交时间")),
            "送达时间",
        ) or parse_time(now_text())

        status_raw = str(pick(data, ("status", "verify_status", "验证状态"), default="") or "").strip()
        confirmed = truthy(
            pick(data, ("source_confirmed", "confirmed", "is_confirmed", "来源已确认", "已确认来源"), default=False),
            default=False,
        ) or status_raw.casefold() in CONFIRMED_WORDS
        status = "已确认" if confirmed else (status_raw or "待确认")

        qualification_type = normalize_qualification_type(
            pick(data, ("qualification_type", "qualification", "track", "资格类型", "资格种类"))
        )
        if not qualification_type:
            if kind in OLD_TIME_KINDS:
                qualification_type = "old_time_review"
            elif kind in CORRECTED_TIME_KINDS:
                qualification_type = "corrected_evidence"

        timestamp = now_text()
        record: dict[str, Any] = {
            "evidence_no": str(
                pick(data, ("evidence_no", "evidenceNo", "credential_no", "凭证编号", "凭据编号"), default="")
                or f"EV-{result_no}-{self.repo.list_records(EVIDENCE_TABLE).__len__() + 1:03d}"
            ),
            "result_no": result_no,
            "kind": kind,
            "kind_label": str(pick(data, ("kind_label", "类型名称"), default=kind)),
            "credential": str(pick(data, ("credential", "token", "time_token", "时间戳令牌", "凭证令牌", "令牌"), default="")),
            "evidence_time": evidence_dt.isoformat(timespec="seconds") if evidence_dt else None,
            "delivered_at": delivered_dt.isoformat(timespec="seconds") if delivered_dt else timestamp,
            "is_late": truthy(pick(data, ("is_late", "late", "late_delivery", "迟到", "延迟补交"), default=False)),
            "status": status,
            "source_confirmed": bool(confirmed),
            "qualification_type": qualification_type,
            "qualification_no": str(pick(data, ("qualification_no", "资格编号"), default="")),
            "content_hash": str(pick(data, ("content_hash", "hash", "文件哈希"), default="")),
            "owner": str(pick(data, ("owner", "负责人", "提交人"), default="补验员")),
            "note": str(pick(data, ("note", "remark", "附注", "说明"), default="")),
            "created_at": timestamp,
            "updated_at": timestamp,
        }
        saved = self.repo.insert(EVIDENCE_TABLE, record)

        # 迟到证明到达时，自动与同一结果上尚未终结的受理案件相遇，但不自动选定来源。
        for case in self.repo.list_records(CASE_TABLE):
            if case.get("result_no") != result_no or case.get("status") in ("已生效", "不予补验"):
                continue
            if saved["id"] not in case.setdefault("evidence_ids", []):
                case["evidence_ids"].append(saved["id"])
            case.setdefault("events", []).append(
                {
                    "at": timestamp,
                    "type": "evidence_arrived",
                    "message": f"证明 {saved['evidence_no']}（{saved['kind']}）到达并关联受理案件；未指定为采用来源",
                    "actor": "时间戳服务/补送渠道",
                    "evidence_id": saved["id"],
                }
            )
            case["updated_at"] = timestamp
            self.repo.upsert(CASE_TABLE, case, business_key="case_no")

        if kind in {"old_timestamp", "corrected_timestamp"}:
            self._upsert_timestamp_mirror(
                number=saved["evidence_no"],
                signed_time=saved.get("evidence_time"),
                token=saved.get("credential") or saved["evidence_no"],
                conclusion=status,
                owner=saved.get("owner", ""),
                note=f"补验凭据镜像；结果 {result_no}；类型 {kind}",
                status=status if status == "已确认" else "待确认",
                extra={"source_result_no": result_no, "evidence_id": saved["id"]},
            )
        return self.present_evidence(saved)

    def confirm_evidence(self, evidence_ref: Any, actor: str = "管理员") -> dict[str, Any]:
        evidence = self._get_evidence_ref(evidence_ref)
        timestamp = now_text()
        evidence["source_confirmed"] = True
        evidence["status"] = "已确认"
        evidence["confirmed_at"] = timestamp
        evidence["confirmed_by"] = actor
        evidence["updated_at"] = timestamp
        self.repo.upsert(EVIDENCE_TABLE, evidence)

        for case in self.repo.list_records(CASE_TABLE):
            if evidence["id"] in case.get("evidence_ids", []) and case.get("status") not in ("已生效", "不予补验"):
                case.setdefault("events", []).append(
                    {
                        "at": timestamp,
                        "type": "source_confirmed",
                        "message": f"凭据 {evidence['evidence_no']} 的来源已确认；仍需在案件中显式选定后才能续办",
                        "actor": actor,
                        "evidence_id": evidence["id"],
                    }
                )
                self.repo.upsert(CASE_TABLE, case, business_key="case_no")
        return self.present_evidence(evidence)

    # ------------------------------------------------------------------
    # 管理员独立资格
    # ------------------------------------------------------------------
    def list_qualifications(self, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        rows = self.repo.list_records(QUALIFICATION_TABLE)
        result_no = pick(params, ("result_no", "resultNo", "结果编号"))
        if result_no:
            wanted = str(result_no).strip().casefold()
            rows = [row for row in rows if wanted == str(row.get("result_no", "")).casefold()]
        return {"items": rows, "total": len(rows)}

    def create_qualification(self, values: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(values)
        result_no = str(pick(data, ("result_no", "resultNo", "结果编号"), default="")).strip()
        qual_type = normalize_qualification_type(pick(data, ("type", "qualification_type", "qualification", "资格类型", "资格种类")))
        if not result_no:
            raise ReverificationError("资格必须关联结果编号")
        if qual_type not in {"old_time_review", "corrected_evidence"}:
            raise ReverificationError("资格类型必须是 old_time_review（旧时间复核）或 corrected_evidence（更正后取证）")

        existing = next(
            (
                row
                for row in self.repo.list_records(QUALIFICATION_TABLE)
                if row.get("result_no") == result_no and row.get("type") == qual_type
            ),
            None,
        )
        timestamp = now_text()
        approved = truthy(
            pick(data, ("approved", "is_approved", "status", "审批状态"), default=True),
            default=True,
        ) or str(pick(data, ("status", "审批状态"), default="已批准")).strip() in APPROVED_WORDS
        code = "OLD" if qual_type == "old_time_review" else "CORRECT"
        record = existing or {
            "id": None,
            "qualification_no": str(pick(data, ("qualification_no", "资格编号"), default=f"QUAL-{result_no}-{code}")),
            "result_no": result_no,
            "type": qual_type,
            "type_label": "旧时间复核" if qual_type == "old_time_review" else "更正后取证",
            "scope": ["review_original_record", "adopt_original_time"]
            if qual_type == "old_time_review"
            else ["collect_corrected_evidence", "adopt_corrected_time"],
            "approver": str(pick(data, ("approver", "approved_by", "审批人", "管理员"), default="管理员")),
            "created_at": timestamp,
        }
        record.update(
            {
                "status": "已批准" if approved else "待批准",
                "approved_at": timestamp if approved else record.get("approved_at"),
                "approver": str(pick(data, ("approver", "approved_by", "审批人", "管理员"), default=record.get("approver", "管理员"))),
                "updated_at": timestamp,
                "note": str(pick(data, ("note", "remark", "附注"), default=record.get("note", ""))),
            }
        )
        saved = self.repo.insert(QUALIFICATION_TABLE, record) if existing is None else self.repo.upsert(QUALIFICATION_TABLE, record, business_key="qualification_no")
        return saved

    def approve_qualification(self, ref: Any, actor: str = "管理员") -> dict[str, Any]:
        text = str(ref).strip()
        qual = self.repo.get_record(QUALIFICATION_TABLE, text) if text.isdigit() else None
        if qual is None:
            qual = next(
                (row for row in self.repo.list_records(QUALIFICATION_TABLE) if text == row.get("qualification_no")),
                None,
            )
        if qual is None:
            raise ReverificationNotFound(f"找不到补验资格：{text}")
        qual["status"] = "已批准"
        qual["approved_at"] = now_text()
        qual["approver"] = actor
        qual["updated_at"] = now_text()
        self.repo.upsert(QUALIFICATION_TABLE, qual, business_key="qualification_no")
        return qual

    def _approved_qualification(self, evidence: Mapping[str, Any]) -> dict[str, Any] | None:
        qualifications = self.repo.list_records(QUALIFICATION_TABLE)
        if evidence.get("qualification_id"):
            qual = self.repo.get_record(QUALIFICATION_TABLE, evidence["qualification_id"])
            if qual and qual.get("status") == "已批准":
                return qual
        wanted_type = evidence.get("qualification_type") or ""
        if not wanted_type:
            if evidence.get("kind") in OLD_TIME_KINDS:
                wanted_type = "old_time_review"
            elif evidence.get("kind") in CORRECTED_TIME_KINDS:
                wanted_type = "corrected_evidence"
        qualification_no = evidence.get("qualification_no")
        return next(
            (
                qual
                for qual in qualifications
                if qual.get("result_no") == evidence.get("result_no")
                and qual.get("status") == "已批准"
                and (not wanted_type or qual.get("type") == wanted_type)
                and (not qualification_no or qual.get("qualification_no") == qualification_no)
            ),
            None,
        )

    # ------------------------------------------------------------------
    # 补验受理案件与待复核
    # ------------------------------------------------------------------
    def _get_case_raw(self, case_ref: Any) -> dict[str, Any]:
        if case_ref is None or str(case_ref).strip() == "":
            raise ReverificationNotFound("缺少补验案件引用")
        text = str(case_ref).strip()
        if text.isdigit():
            case = self.repo.get_record(CASE_TABLE, int(text))
            if case:
                return case
        for case in self.repo.list_records(CASE_TABLE):
            if text in {case.get("case_no"), case.get("acceptance_no"), case.get("review_no")}:
                return case
        raise ReverificationNotFound(f"找不到补验案件：{text}")

    def _add_event(self, case: dict[str, Any], event_type: str, message: str, actor: str = "system", **extra: Any) -> None:
        event = {"at": now_text(), "type": event_type, "message": message, "actor": actor}
        event.update(extra)
        case.setdefault("events", []).append(event)
        case["updated_at"] = now_text()

    def get_case_detail(self, case_ref: Any) -> dict[str, Any]:
        case = self._get_case_raw(case_ref)
        loc = self._location_by_id(case.get("location_id")) or self._location_by_result(case["result_no"])
        evidence = [
            row
            for row in self.repo.list_records(EVIDENCE_TABLE)
            if row.get("result_no") == case["result_no"]
        ]
        qualifications = [
            row
            for row in self.repo.list_records(QUALIFICATION_TABLE)
            if row.get("result_no") == case["result_no"]
        ]
        detail = dict(case)
        detail["location"] = self.present_location(loc) if loc else None
        detail["evidence"] = [self.present_evidence(row) for row in evidence]
        detail["qualifications"] = qualifications
        detail["review_queue"] = case.get("status") == "待复核"
        detail["adoption"] = case.get("adoption")
        detail["source_snapshot"] = case.get("source_snapshot")
        detail["available_sources"] = [
            {
                "evidence_id": item["id"],
                "evidence_no": item["evidence_no"],
                "kind": item["kind"],
                "time": item.get("evidence_time"),
                "status": item.get("status"),
                "source_confirmed": bool(item.get("source_confirmed")),
                "qualification_type": item.get("qualification_type"),
            }
            for item in evidence
        ]
        return detail

    def list_cases(self, params: Mapping[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        try:
            page = max(1, int(pick(params, ("page", "pageNo"), default=1)))
            size = min(200, max(1, int(pick(params, ("size", "pageSize"), default=20))))
        except (TypeError, ValueError):
            raise ReverificationError("分页参数必须是整数")

        rows = self.repo.list_records(CASE_TABLE)
        status = pick(params, ("status", "案件状态"))
        if status:
            wanted = str(status).strip()
            rows = [row for row in rows if row.get("status") == wanted or str(row.get("status", "")).casefold() == wanted.casefold()]
        result_no = pick(params, ("result_no", "resultNo", "结果编号"))
        if result_no:
            wanted = str(result_no).strip().casefold()
            rows = [row for row in rows if wanted == str(row.get("result_no", "")).casefold()]
        if truthy(pick(params, ("review_queue", "待复核"), default=False)):
            rows = [row for row in rows if row.get("status") == "待复核"]
        keyword = pick(params, ("keyword", "q"))
        if keyword:
            needle = str(keyword).casefold()
            rows = [row for row in rows if needle in json.dumps(row, ensure_ascii=False).casefold()]
        rows.sort(key=lambda row: int(row.get("id", 0)), reverse=True)
        total = len(rows)
        page_rows = rows[(page - 1) * size : (page - 1) * size + size]
        return {"items": [self.get_case_detail(row["id"]) for row in page_rows], "total": total, "page": page, "size": size}

    def review_queue(self, page: int = 1, size: int = 50) -> dict[str, Any]:
        return self.list_cases({"review_queue": True, "page": page, "size": size})

    def create_case(self, values: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(values)
        location_ref = pick(
            data,
            (
                "location_id",
                "location_ref",
                "locationId",
                "result_no",
                "resultNo",
                "lookup_credential",
                "lookup_token",
                "lookupCredential",
                "结果编号",
                "查找凭证",
            ),
        )
        if location_ref is None:
            raise ReverificationError("提交补验受理必须指定 result_no、location_id 或补验查找凭证")
        loc = self.get_location_by_ref(location_ref)

        lookup = pick(data, ("lookup_credential", "lookup_token", "lookupCredential", "查找凭证"))
        if lookup:
            lookup_loc = self.get_location_by_ref(lookup)
            if lookup_loc.get("result_no") != loc.get("result_no"):
                raise ReverificationError("补验查找凭证与受理结果不一致")

        # 若引用来自既有通用签名结果投影，先物化为专用定位记录，后续案件、
        # 凭据和快照才能稳定关联整数 location_id。
        if loc.get("_source") == "generic-result" or not isinstance(loc.get("id"), int):
            if not str(loc.get("certificate_no") or "").strip():
                raise ReverificationError("该签名结果缺少证书编号，请先补登证书编号后再提交补验受理")
            loc = self.create_location(
                {
                    "result_no": loc["result_no"],
                    "location_no": loc.get("location_no"),
                    "certificate_no": loc.get("certificate_no"),
                    "signature_value": loc.get("signature_value"),
                    "signed_at": loc.get("signed_at"),
                    "original_signed_at": loc.get("original_signed_at"),
                    "corrected_signed_at": loc.get("corrected_signed_at"),
                    "time_corrected": loc.get("time_corrected"),
                    "verify_conclusion": loc.get("verify_conclusion"),
                    "source_confirmed": loc.get("source_confirmed"),
                    "round_id": loc.get("round_id"),
                    "lookup_credential": loc.get("lookup_credential"),
                    "owner": loc.get("owner"),
                    "note": loc.get("note"),
                }
            )

        existing_cases = self.repo.list_records(CASE_TABLE)
        case_id = max((int(row.get("id", 0)) for row in existing_cases), default=0) + 1
        result_no = loc["result_no"]
        case_no = str(pick(data, ("case_no", "caseNo", "案件编号"), default=f"RV-{result_no}-{case_id:03d}"))
        if any(row.get("case_no") == case_no for row in existing_cases):
            raise ReverificationError(f"补验案件编号已存在：{case_no}")
        acceptance_no = str(pick(data, ("acceptance_no", "acceptanceNo", "受理编号"), default=f"ACC-{result_no}"))
        accepted_by = str(pick(data, ("accepted_by", "acceptor", "operator", "补验员", "受理人"), default="补验员"))
        evidence_rows = [
            row for row in self.repo.list_records(EVIDENCE_TABLE) if row.get("result_no") == result_no
        ]
        qualification_rows = [
            row
            for row in self.repo.list_records(QUALIFICATION_TABLE)
            if row.get("result_no") == result_no and row.get("status") == "已批准"
        ]
        timestamp = now_text()
        case: dict[str, Any] = {
            "id": case_id,
            "case_no": case_no,
            "acceptance_no": acceptance_no,
            "result_no": result_no,
            "location_id": loc["id"],
            "certificate_no": loc.get("certificate_no"),
            "round_id": loc.get("round_id"),
            "status": "已受理",
            "stage": "acceptance_submitted",
            "accepted_by": accepted_by,
            "selected_evidence_id": None,
            "evidence_ids": [row["id"] for row in evidence_rows],
            "qualification_ids": [row["id"] for row in qualification_rows],
            "adoption": None,
            "adopted_time": None,
            "adopted_basis": None,
            "review_queue": False,
            "review_no": None,
            "timestamp_record_no": None,
            "source_snapshot": None,
            "followup_location_ids": [],
            "followup_evidence_ids": [],
            "interrupt_reason": None,
            "events": [],
            "created_at": timestamp,
            "updated_at": timestamp,
        }
        self._add_event(
            case,
            "acceptance_submitted",
            f"{accepted_by}提交 {result_no} 的补验受理；未指定时间凭据，旧时间复核与更正后取证两项资格保持独立",
            actor=accepted_by,
            lookup_credential=loc.get("lookup_credential"),
        )
        if evidence_rows:
            self._add_event(
                case,
                "evidence_dispatched",
                "受理时关联该结果已送达的证明："
                + "、".join(f"{row['evidence_no']}({row['kind']})" for row in evidence_rows)
                + "；均未被混选为采用来源",
                actor="system",
            )
        self.repo.upsert(CASE_TABLE, case, business_key="case_no")

        selected_ref = pick(
            data,
            ("evidence_id", "selected_evidence_id", "credential_id", "evidence_ref", "evidenceNo", "凭据编号"),
        )
        if selected_ref is not None and str(selected_ref).strip():
            return self.select_evidence(case_id, selected_ref, actor=accepted_by)
        return self.get_case_detail(case_id)

    def select_evidence(self, case_ref: Any, evidence_ref: Any, actor: str = "补验员") -> dict[str, Any]:
        case = self._get_case_raw(case_ref)
        if case.get("status") == "已生效":
            raise ReverificationError(
                "原补验已经生效，采用时间和来源已冻结；另一轮证明必须登记为独立轮次，不能回写本案件"
            )
        evidence = self._get_evidence_ref(evidence_ref)
        if evidence.get("result_no") != case.get("result_no"):
            raise ReverificationError("凭据与补验案件的结果编号不一致，禁止跨结果拼配")
        loc = self._location_by_id(case.get("location_id")) or self._location_by_result(case["result_no"])

        # 来源确认是不可绕过的前置条件：未确认来源时，即使文件已经迟到送达，
        # 也只能进入“时间戳补验待核”，不能继续核对资格或签出。
        if not evidence.get("source_confirmed") or evidence.get("status") != "已确认":
            case["status"] = "时间戳补验待核"
            self._add_event(
                case,
                "source_unconfirmed",
                f"凭据 {evidence['evidence_no']} 尚无已确认来源；不能与原签章凑成已补验",
                actor=actor,
                evidence_id=evidence["id"],
            )
            self.repo.upsert(CASE_TABLE, case, business_key="case_no")
            raise ReverificationError(
                "来源未确认：时间戳补验仍待核，不能据迟到文件直接签出",
                entry=self.get_case_detail(case["id"]),
            )

        qualification = self._approved_qualification(evidence)
        if qualification is None:
            raise ReverificationError(
                f"凭据 {evidence['evidence_no']} 没有对应的管理员已批准独立资格，不能作为 {case['result_no']} 的采用依据"
            )

        kind = evidence.get("kind", "credential")
        if kind in OLD_TIME_KINDS:
            basis = "original_time"
            basis_label = "旧时间复核：采用先前时间戳凭据对应的原记录时间"
            expected_time = loc.get("original_signed_at") if loc else None
            adopted_time = evidence.get("evidence_time") or expected_time
        elif kind in CORRECTED_TIME_KINDS:
            basis = "corrected_time"
            basis_label = "更正后证明：采用新补送凭据对应的更正后签章时间"
            expected_time = (loc.get("corrected_signed_at") or loc.get("signed_at")) if loc else None
            adopted_time = evidence.get("evidence_time") or expected_time
        else:
            basis = "credential_time"
            basis_label = evidence.get("kind_label") or "凭据记载时间"
            expected_time = None
            adopted_time = evidence.get("evidence_time")

        if expected_time and adopted_time:
            expected_moment = parse_time(expected_time, "定位保留时间")
            adopted_moment = parse_time(adopted_time, "凭据时间")
            if expected_moment and adopted_moment and expected_moment != adopted_moment:
                raise ReverificationError(
                    f"凭据时间 {adopted_time} 与定位保留的{basis_label} {expected_time} 不一致；禁止混拼时间来源"
                )

        adoption = {
            "basis": basis,
            "basis_label": basis_label,
            "time": adopted_time,
            "evidence_id": evidence["id"],
            "evidence_no": evidence["evidence_no"],
            "evidence_kind": kind,
            "credential": evidence.get("credential") or evidence["evidence_no"],
            "qualification_id": qualification["id"],
            "qualification_no": qualification["qualification_no"],
            "qualification_type": qualification["type"],
            "result_no": case["result_no"],
            "certificate_no": case.get("certificate_no"),
            "location_id": case.get("location_id"),
            "lookup_credential": loc.get("lookup_credential") if loc else None,
            "source_confirmed": True,
            "selected_at": now_text(),
            "adoption_version": "single-source-v1",
        }
        case["selected_evidence_id"] = evidence["id"]
        case["adoption"] = adoption
        case["adopted_time"] = adopted_time
        case["adopted_basis"] = basis
        case["status"] = "待时间戳续办"
        self._add_event(
            case,
            "evidence_selected",
            f"显式选定唯一采用依据：{basis_label}；时间 {adopted_time}；凭据 {evidence['evidence_no']}；资格 {qualification['qualification_no']}",
            actor=actor,
            evidence_id=evidence["id"],
        )
        self.repo.upsert(CASE_TABLE, case, business_key="case_no")
        return self.get_case_detail(case["id"])

    def resume_case(self, case_ref: Any, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        data = dict(payload or {})
        case = self._get_case_raw(case_ref)
        loc = self._location_by_id(case.get("location_id")) or self._location_by_result(case["result_no"])
        lookup = pick(data, ("lookup_credential", "lookup_token", "lookupCredential", "查找凭证"))
        if lookup:
            lookup_loc = self.get_location_by_ref(lookup)
            if lookup_loc.get("result_no") != case.get("result_no"):
                raise ReverificationError("补验查找凭证与案件结果不一致，时间戳服务不能跨结果续办")
        actor = str(pick(data, ("actor", "operator", "operator_name", "办理人"), default="时间戳服务"))

        if case.get("status") == "办理中断":
            case["status"] = "已受理"
            self._add_event(case, "recovered", "办理中断已恢复；可按结果编号和原时间区间重新定位并续办", actor=actor)

        if case.get("status") == "已生效":
            snapshot = case.get("source_snapshot") or case.get("adoption") or {}
            return {
                "ok": True,
                "message": "原补验已生效，时间戳续办沿用已冻结的真实采用依据",
                "case": self.get_case_detail(case["id"]),
                "scope": ["read_frozen_source", "do_not_rewrite_adoption"],
                "can_issue_timestamp": False,
                "adopted_time": snapshot.get("time"),
            }

        adoption = case.get("adoption")
        if not adoption or not adoption.get("source_confirmed"):
            case["status"] = "时间戳补验待核"
            self._add_event(
                case,
                "timestamp_pending",
                f"时间戳服务凭查找凭证 {loc.get('lookup_credential') if loc else ''} 续办 {case['result_no']}，但没有已确认采用来源；保持待核，不签出",
                actor=actor,
            )
            self.repo.upsert(CASE_TABLE, case, business_key="case_no")
            return {
                "ok": False,
                "message": "没有已确认来源，时间戳补验仍待核，不能据迟到文件直接签出",
                "case": self.get_case_detail(case["id"]),
                "scope": ["按查找凭证定位原签章", "确认时间凭据来源", "重新显式选择唯一依据"],
                "can_issue_timestamp": False,
            }

        evidence = self.repo.get_record(EVIDENCE_TABLE, adoption.get("evidence_id"))
        if not evidence or not evidence.get("source_confirmed") or evidence.get("status") != "已确认":
            case["status"] = "时间戳补验待核"
            self._add_event(case, "timestamp_pending", "选定凭据的来源状态不再是已确认，时间戳补验退回待核", actor=actor)
            self.repo.upsert(CASE_TABLE, case, business_key="case_no")
            return {
                "ok": False,
                "message": "采用凭据来源未确认，时间戳补验仍待核",
                "case": self.get_case_detail(case["id"]),
                "scope": ["确认来源"],
                "can_issue_timestamp": False,
            }

        if adoption.get("basis") == "original_time":
            scope = [
                "复核原记录时间",
                "沿用先前时间戳凭据",
                "生成原时间复核结果",
                "送入待复核清单",
            ]
            conclusion = "旧时间复核续办通过"
        else:
            scope = [
                "采集并核对更正后证明",
                "沿用新补送凭据",
                "生成更正后时间证明",
                "送入待复核清单",
            ]
            conclusion = "更正后取证续办通过"

        timestamp_no = f"TS-REV-{case['result_no']}-{adoption['basis']}"
        token = adoption.get("credential") or f"TOKEN-{timestamp_no}"
        self._upsert_timestamp_mirror(
            number=timestamp_no,
            signed_time=adoption.get("time"),
            token=token,
            conclusion=conclusion,
            owner=actor,
            note=(
                f"凭补验查找凭证 {adoption.get('lookup_credential')} 续办 {case['result_no']}；"
                f"实际依据 {adoption.get('evidence_no')}；时间 {adoption.get('time')}；禁止混拼"
            ),
            status="已确认",
            extra={
                "source_result_no": case["result_no"],
                "adoption_basis": adoption.get("basis"),
                "adopted_time": adoption.get("time"),
                "lookup_credential": adoption.get("lookup_credential"),
                "case_id": case["id"],
            },
        )

        review_no = f"REVQ-{case['result_no']}-{case['id']:03d}"
        timestamp = now_text()
        case["status"] = "待复核"
        case["review_queue"] = True
        case["review_no"] = review_no
        case["timestamp_record_no"] = timestamp_no
        case["continued_at"] = timestamp
        case["updated_at"] = timestamp
        self._add_event(
            case,
            "timestamp_continued",
            f"时间戳服务凭 {adoption.get('lookup_credential')} 续办成功；按 {adoption['basis_label']} 采用 {adoption['time']}，补验结果 {review_no} 落入待复核清单",
            actor=actor,
            timestamp_record_no=timestamp_no,
            review_no=review_no,
            scope=scope,
        )
        self.repo.upsert(CASE_TABLE, case, business_key="case_no")
        return {
            "ok": True,
            "message": (
                f"时间戳服务已凭补验查找凭证续办 {case['result_no']}；"
                f"实际采用{adoption.get('basis_label', adoption.get('basis'))}，"
                f"时间 {adoption.get('time')}，补验结果已进入待复核清单"
            ),
            "case": self.get_case_detail(case["id"]),
            "scope": scope,
            "can_issue_timestamp": True,
            "timestamp_no": timestamp_no,
            "review_no": review_no,
        }

    def timestamp_continue(self, values: Mapping[str, Any]) -> dict[str, Any]:
        data = dict(values)
        ref = pick(
            data,
            ("lookup_credential", "lookup_token", "lookupCredential", "lookup", "result_no", "resultNo", "结果编号", "查找凭证"),
        )
        if not ref:
            raise ReverificationError("时间戳服务续办必须携带补验查找凭证或结果编号")
        loc = self.get_location_by_ref(ref)
        case_ref = pick(data, ("case_id", "caseId", "case_ref", "案件ID"))
        if case_ref:
            case = self._get_case_raw(case_ref)
        else:
            cases = [
                row
                for row in self.repo.list_records(CASE_TABLE)
                if row.get("result_no") == loc["result_no"] and row.get("status") != "不予补验"
            ]
            if not cases:
                raise ReverificationError(f"结果 {loc['result_no']} 尚未提交补验受理，不能仅凭定位凭证续办")
            case = max(cases, key=lambda row: int(row.get("id", 0)))

        evidence_ref = pick(data, ("evidence_id", "evidence_ref", "credential_id", "凭据编号"))
        if evidence_ref is not None and str(evidence_ref).strip():
            self.select_evidence(case["id"], evidence_ref, actor="时间戳服务")
        return self.resume_case(case["id"], data)

    def review_case(self, case_ref: Any, values: Mapping[str, Any] | None = None) -> dict[str, Any]:
        data = dict(values or {})
        case = self._get_case_raw(case_ref)
        decision = str(pick(data, ("decision", "action", "review_result", "结论", "复核结论"), default="approve")).strip().casefold()
        reviewer = str(pick(data, ("reviewer", "reviewed_by", "复核员", "复核人"), default="复核员"))
        remark = str(pick(data, ("remark", "note", "复核意见"), default=""))
        timestamp = now_text()

        if case.get("status") != "待复核":
            raise ReverificationError(f"案件当前状态为「{case.get('status')}」，只有待复核案件可以作出复核结论")

        if decision in {"approve", "approved", "pass", "passed", "通过", "复核通过", "同意", "生效"}:
            adoption = case.get("adoption")
            if not adoption:
                raise ReverificationError("案件缺少实际采用来源，不能复核生效")
            snapshot = copy.deepcopy(adoption)
            loc = self._location_by_id(case.get("location_id")) or self._location_by_result(case["result_no"])
            snapshot.update(
                {
                    "frozen_at": timestamp,
                    "reviewer": reviewer,
                    "review_remark": remark,
                    "location_snapshot": {
                        "result_no": case.get("result_no"),
                        "certificate_no": case.get("certificate_no"),
                        "current_signed_at": loc.get("signed_at") if loc else None,
                        "original_signed_at": loc.get("original_signed_at") if loc else None,
                        "lookup_credential": loc.get("lookup_credential") if loc else None,
                    },
                }
            )
            case["source_snapshot"] = snapshot
            case["status"] = "已生效"
            case["review_queue"] = False
            case["effective_at"] = timestamp
            case["reviewed_by"] = reviewer
            self._add_event(
                case,
                "review_approved",
                f"复核通过，{case['result_no']} 原补验生效；实际采用 {snapshot.get('basis_label')} / {snapshot.get('time')}，来源快照已冻结",
                actor=reviewer,
                remark=remark,
            )
        elif decision in {"reject", "rejected", "refuse", "拒绝", "不予补验", "驳回"}:
            case["status"] = "不予补验"
            case["review_queue"] = False
            case["reviewed_at"] = timestamp
            case["reviewed_by"] = reviewer
            self._add_event(case, "review_rejected", f"复核不予补验：{remark or '来源或时间依据不足'}", actor=reviewer)
        else:
            raise ReverificationError(f"未知复核结论：{decision}")

        case["updated_at"] = timestamp
        self.repo.upsert(CASE_TABLE, case, business_key="case_no")
        return self.get_case_detail(case["id"])

    def interrupt_case(self, case_ref: Any, values: Mapping[str, Any] | None = None) -> dict[str, Any]:
        data = dict(values or {})
        case = self._get_case_raw(case_ref)
        if case.get("status") == "已生效":
            raise ReverificationError("已生效案件不能再标记办理中断")
        reason = str(pick(data, ("reason", "message", "中断原因"), default="迟到证明未齐，办理中断"))
        timestamp = now_text()
        case["status"] = "办理中断"
        case["interrupt_reason"] = reason
        case["interrupted_at"] = timestamp
        self._add_event(case, "interrupted", reason, actor=pick(data, ("actor", "操作人"), default="补验员"))
        self.repo.upsert(CASE_TABLE, case, business_key="case_no")
        return self.get_case_detail(case["id"])

    def recover_case(self, case_ref: Any, values: Mapping[str, Any] | None = None) -> dict[str, Any]:
        data = dict(values or {})
        case = self._get_case_raw(case_ref)
        timestamp = now_text()
        case["status"] = "已受理"
        case["recovered_at"] = timestamp
        self._add_event(
            case,
            "recovered",
            "办理恢复；定位记录和查找凭证持久保留，仍可按结果编号、证书和原时间区间检索",
            actor=pick(data, ("actor", "操作人"), default="补验员"),
        )
        self.repo.upsert(CASE_TABLE, case, business_key="case_no")
        return self.get_case_detail(case["id"])

    def register_another_round(self, case_ref: Any, values: Mapping[str, Any]) -> dict[str, Any]:
        """原案件生效后登记独立新一轮证明；旧案件的采用快照不得变化。"""
        data = dict(values)
        case = self._get_case_raw(case_ref)
        if case.get("status") != "已生效":
            raise ReverificationError("只有原补验已生效后，才在原案件上登记另一轮证明")

        location_data = dict(data.get("location") if isinstance(data.get("location"), Mapping) else data)
        if not location_data.get("result_no") and not location_data.get("resultNo"):
            location_data["result_no"] = f"R-ROUND-{case['result_no']}-{len(self.repo.list_records(LOCATION_TABLE)) + 1:02d}"
        location_data.setdefault("round_id", f"ROUND-ANOTHER-{now_text()[:10]}")
        location_data.setdefault("certificate_no", case.get("certificate_no") or "CERT-ANOTHER-ROUND")
        location_data.setdefault("signed_at", now_text())
        location_data.setdefault("verify_conclusion", "验签通过")
        new_location = self.create_location(location_data)

        new_evidence = None
        evidence_data = data.get("evidence")
        if isinstance(evidence_data, Mapping):
            evidence_payload = dict(evidence_data)
            evidence_payload.setdefault("result_no", new_location["result_no"])
            new_evidence = self.create_evidence(evidence_payload)

        timestamp = now_text()
        case.setdefault("followup_location_ids", []).append(new_location["id"])
        if new_evidence:
            case.setdefault("followup_evidence_ids", []).append(new_evidence["id"])
        self._add_event(
            case,
            "another_round_registered",
            f"原补验生效后登记另一轮独立记录 {new_location['result_no']}；原采用时间 {case.get('adopted_time')} 与来源快照保持不变",
            actor=pick(data, ("actor", "operator"), default="补验员"),
        )
        case["updated_at"] = timestamp
        self.repo.upsert(CASE_TABLE, case, business_key="case_no")
        return {
            "ok": True,
            "message": f"另一轮记录 {new_location['result_no']} 已独立检索；原案件仍按真实采用依据回查",
            "old_case": self.get_case_detail(case["id"]),
            "new_location": new_location,
            "new_evidence": new_evidence,
        }

    # ------------------------------------------------------------------
    # 可重复载入的 R20/R21 验收场景
    # ------------------------------------------------------------------
    def seed_canonical_scenario(self, *, reset_first: bool = True, start_acceptance: bool = False) -> dict[str, Any]:
        if reset_first:
            self.reset()

        r20 = self.create_location(
            {
                "result_no": "R20",
                "location_no": "LOC-R20",
                "certificate_no": "CERT-REV-SAME",
                "certificate_subject": "补验同证书示例",
                "signature_value": "SIG-VALUE-R20-REAL",
                "signed_at": "2026-12-01T10:00:05+08:00",
                "original_signed_at": "2026-12-01T10:01:00+08:00",
                "corrected_signed_at": "2026-12-01T10:00:05+08:00",
                "time_corrected": True,
                "correction_reason": "旧签章时间误记为 10:01，按真实签章更正为 10:00:05",
                "verify_conclusion": "验签通过",
                "source_confirmed": True,
                "round_id": "ROUND-202612-01",
                "lookup_credential": "BV-LOOKUP-R20",
                "owner": "补验员",
                "note": "R20 真实签章；旧时间保留用于旧时间复核",
            }
        )
        r21 = self.create_location(
            {
                "result_no": "R21",
                "location_no": "LOC-R21",
                "certificate_no": "CERT-REV-SAME",
                "signature_value": "SIG-VALUE-R21-REAL",
                "signed_at": "2026-12-01T10:00:42+08:00",
                "verify_conclusion": "验签通过",
                "source_confirmed": True,
                "round_id": "ROUND-202612-01",
                "lookup_credential": "BV-LOOKUP-R21",
                "owner": "补验员",
                "note": "与 R20 同证书、同一分钟，但结果编号独立",
            }
        )
        r22 = self.create_location(
            {
                "result_no": "R22",
                "location_no": "LOC-R22",
                "certificate_no": "CERT-REV-UNCONFIRMED",
                "signature_value": "SIG-VALUE-R22-UNKNOWN",
                "signed_at": "2026-12-01T11:00:00+08:00",
                "verify_conclusion": "待核验",
                "source_confirmed": False,
                "source_status": "待确认",
                "round_id": "ROUND-202612-01",
                "lookup_credential": "BV-LOOKUP-R22",
                "owner": "补验员",
                "note": "原签章缺少已确认来源的负向场景",
            }
        )
        r30 = self.create_location(
            {
                "result_no": "R30",
                "location_no": "LOC-R30",
                "certificate_no": "CERT-ROUND-OTHER",
                "signature_value": "SIG-VALUE-R30-OTHER-ROUND",
                "signed_at": "2026-12-02T09:15:00+08:00",
                "verify_conclusion": "验签通过",
                "source_confirmed": True,
                "round_id": "ROUND-OTHER-202612",
                "lookup_credential": "BV-LOOKUP-R30",
                "owner": "另一轮补验员",
                "note": "相互独立的另一轮记录",
            }
        )

        q_old = self.create_qualification(
            {
                "qualification_no": "QUAL-R20-OLD",
                "result_no": "R20",
                "type": "old_time_review",
                "status": "已批准",
                "approver": "管理员",
                "note": "批准 R20 旧时间复核独立资格",
            }
        )
        q_correct = self.create_qualification(
            {
                "qualification_no": "QUAL-R20-CORRECT",
                "result_no": "R20",
                "type": "corrected_evidence",
                "status": "已批准",
                "approver": "管理员",
                "note": "批准 R20 更正后取证独立资格",
            }
        )

        e_old = self.create_evidence(
            {
                "evidence_no": "TS-OLD-R20",
                "result_no": "R20",
                "kind": "old_timestamp",
                "credential": "TOKEN-TS-OLD-R20",
                "evidence_time": "2026-12-01T10:01:00+08:00",
                "delivered_at": "2026-12-01T10:05:00+08:00",
                "status": "已确认",
                "source_confirmed": True,
                "qualification_type": "old_time_review",
                "qualification_no": "QUAL-R20-OLD",
                "owner": "时间戳服务",
                "note": "先前时间戳凭据，仍获准复核原记录",
            }
        )
        e_correction = self.create_evidence(
            {
                "evidence_no": "CORR-R20",
                "result_no": "R20",
                "kind": "correction_proof",
                "credential": "HASH-CORR-R20",
                "evidence_time": "2026-12-01T10:00:05+08:00",
                "delivered_at": "2026-12-01T10:10:00+08:00",
                "status": "已确认",
                "source_confirmed": True,
                "qualification_type": "corrected_evidence",
                "qualification_no": "QUAL-R20-CORRECT",
                "owner": "管理员",
                "note": "R20 签章时间更正证明",
            }
        )
        e_new = self.create_evidence(
            {
                "evidence_no": "TS-NEW-R20-LATE",
                "result_no": "R20",
                "kind": "corrected_timestamp",
                "credential": "TOKEN-TS-NEW-R20-LATE",
                "evidence_time": "2026-12-01T10:00:05+08:00",
                "delivered_at": "2026-12-01T10:25:00+08:00",
                "is_late": True,
                "status": "已确认",
                "source_confirmed": True,
                "qualification_type": "corrected_evidence",
                "qualification_no": "QUAL-R20-CORRECT",
                "owner": "时间戳服务",
                "note": "新补送的迟到时间戳凭据，获准用于更正后的证明",
            }
        )
        e_r22_late = self.create_evidence(
            {
                "evidence_no": "LATE-FILE-R22",
                "result_no": "R22",
                "kind": "late_proof",
                "credential": "FILE-HASH-LATE-R22",
                "evidence_time": "2026-12-01T11:00:00+08:00",
                "delivered_at": "2026-12-01T11:30:00+08:00",
                "is_late": True,
                "status": "已送达",
                "source_confirmed": False,
                "owner": "补送渠道",
                "note": "迟到文件，但原签章和来源均未确认",
            }
        )
        e_r30 = self.create_evidence(
            {
                "evidence_no": "TS-R30-OTHER",
                "result_no": "R30",
                "kind": "old_timestamp",
                "credential": "TOKEN-TS-R30-OTHER",
                "evidence_time": "2026-12-02T09:15:00+08:00",
                "status": "已确认",
                "source_confirmed": True,
                "qualification_type": "old_time_review",
                "owner": "时间戳服务",
            }
        )

        result: dict[str, Any] = {
            "ok": True,
            "message": "已载入 R20/R21 同证书同分钟、R22 未确认来源和 R30 独立轮次场景",
            "locations": [r20, r21, r22, r30],
            "qualifications": [q_old, q_correct],
            "evidence": [e_old, e_correction, e_new, e_r22_late, e_r30],
            "case": None,
        }
        if start_acceptance:
            result["case"] = self.create_case(
                {"result_no": "R20", "accepted_by": "补验员", "lookup_credential": "BV-LOOKUP-R20"}
            )
        return result


reverification_service = ReverificationService()
