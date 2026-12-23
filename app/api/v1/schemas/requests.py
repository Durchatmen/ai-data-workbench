from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, model_validator


class Filters(BaseModel):
    # 列表、总览和巡检共用筛选字段及日期边界规则。
    model_config = ConfigDict(extra="forbid")

    brand_id: str | None = None
    asset_id: str | None = None
    platform: str | None = None
    date_from: date | None = None
    date_to: date | None = None

    @model_validator(mode="after")
    def check_dates(self):
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("起始业务日不得晚于结束业务日")
        return self


class ReanalysisRequest(BaseModel):
    capture_id: str | None = None


class RecoveryRequest(BaseModel):
    finding_id: str


class AuditRequest(Filters):
    as_of: datetime

    @model_validator(mode="after")
    def check_offset(self):
        # 交互式巡检必须明确时区，避免不同客户端用相同的本地时间查到不同的数据。
        if self.as_of.utcoffset() is None:
            raise ValueError("巡检基准需包含时区偏移")
        return self
