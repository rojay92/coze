from coze_coding_dev_sdk.database import Base

from typing import Optional
import datetime

from sqlalchemy import BigInteger, Boolean, Column, DateTime, Double, Index, Integer, JSON, Numeric, PrimaryKeyConstraint, String, Table, Text, func, text
from sqlalchemy.dialects.postgresql import OID
from sqlalchemy.orm import Mapped, mapped_column

class HealthCheck(Base):
    __tablename__ = 'health_check'
    __table_args__ = (
        PrimaryKeyConstraint('id', name='health_check_pkey'),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    updated_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime(True), server_default=text('now()'))


t_pg_stat_statements = Table(
    'pg_stat_statements', Base.metadata,
    Column('userid', OID),
    Column('dbid', OID),
    Column('toplevel', Boolean),
    Column('queryid', BigInteger),
    Column('query', Text),
    Column('plans', BigInteger),
    Column('total_plan_time', Double(53)),
    Column('min_plan_time', Double(53)),
    Column('max_plan_time', Double(53)),
    Column('mean_plan_time', Double(53)),
    Column('stddev_plan_time', Double(53)),
    Column('calls', BigInteger),
    Column('total_exec_time', Double(53)),
    Column('min_exec_time', Double(53)),
    Column('max_exec_time', Double(53)),
    Column('mean_exec_time', Double(53)),
    Column('stddev_exec_time', Double(53)),
    Column('rows', BigInteger),
    Column('shared_blks_hit', BigInteger),
    Column('shared_blks_read', BigInteger),
    Column('shared_blks_dirtied', BigInteger),
    Column('shared_blks_written', BigInteger),
    Column('local_blks_hit', BigInteger),
    Column('local_blks_read', BigInteger),
    Column('local_blks_dirtied', BigInteger),
    Column('local_blks_written', BigInteger),
    Column('temp_blks_read', BigInteger),
    Column('temp_blks_written', BigInteger),
    Column('shared_blk_read_time', Double(53)),
    Column('shared_blk_write_time', Double(53)),
    Column('local_blk_read_time', Double(53)),
    Column('local_blk_write_time', Double(53)),
    Column('temp_blk_read_time', Double(53)),
    Column('temp_blk_write_time', Double(53)),
    Column('wal_records', BigInteger),
    Column('wal_fpi', BigInteger),
    Column('wal_bytes', Numeric),
    Column('jit_functions', BigInteger),
    Column('jit_generation_time', Double(53)),
    Column('jit_inlining_count', BigInteger),
    Column('jit_inlining_time', Double(53)),
    Column('jit_optimization_count', BigInteger),
    Column('jit_optimization_time', Double(53)),
    Column('jit_emission_count', BigInteger),
    Column('jit_emission_time', Double(53)),
    Column('jit_deform_count', BigInteger),
    Column('jit_deform_time', Double(53)),
    Column('stats_since', DateTime(True)),
    Column('minmax_stats_since', DateTime(True))
)


t_pg_stat_statements_info = Table(
    'pg_stat_statements_info', Base.metadata,
    Column('dealloc', BigInteger),
    Column('stats_reset', DateTime(True))
)


class ReportRecord(Base):
    """检测报告审核结构化数据表（以 report_id 关联）"""
    __tablename__ = "report_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, comment="报告业务ID（关联键）")
    report_no: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, comment="报告编号")
    report_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True, comment="报告文件地址")
    project_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, comment="工程名称")
    client_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, comment="委托单位")
    org_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, comment="检测机构")
    report_date: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, comment="报告日期")
    report_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True, comment="报告解析全文文本")
    structured_data: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True, comment="审核所需结构化数据")
    knowledge_doc_ids: Mapped[Optional[list]] = mapped_column(JSON, nullable=True, comment="知识库文档ID列表")
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime(timezone=True), onupdate=func.now(), nullable=True)

    __table_args__ = (
        Index("ix_report_records_report_id", "report_id"),
        Index("ix_report_records_report_no", "report_no"),
        Index("ix_report_records_created_at", "created_at"),
    )


class CommissionRecord(Base):
    """委托单结构化数据表（以 report_id 关联到所属报告）"""
    __tablename__ = "commission_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, comment="报告业务ID（关联键，一份委托单归属一个报告）")
    report_no: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, comment="报告编号")
    commission_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True, comment="委托单文件地址")
    commission_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True, comment="委托单解析全文文本")
    project_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, comment="工程名称")
    client_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, comment="委托单位")
    org_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, comment="检测机构")
    commission_date: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, comment="委托日期")
    structured_data: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True, comment="审核所需委托单结构化数据")
    knowledge_doc_ids: Mapped[Optional[list]] = mapped_column(JSON, nullable=True, comment="委托单知识库文档ID列表")
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime(timezone=True), onupdate=func.now(), nullable=True)

    __table_args__ = (
        Index("ix_commission_records_report_id", "report_id"),
        Index("ix_commission_records_created_at", "created_at"),
    )


class OriginalRecordRecord(Base):
    """原始记录结构化数据表（以 report_id 关联到所属报告）"""
    __tablename__ = "original_record_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, comment="报告业务ID（关联键，一份原始记录归属一个报告）")
    report_no: Mapped[Optional[str]] = mapped_column(String(128), nullable=True, comment="报告编号")
    record_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True, comment="原始记录文件地址")
    record_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True, comment="原始记录解析全文文本")
    project_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, comment="工程名称")
    org_name: Mapped[Optional[str]] = mapped_column(String(255), nullable=True, comment="检测机构")
    record_date: Mapped[Optional[str]] = mapped_column(String(32), nullable=True, comment="检测/记录日期")
    structured_data: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True, comment="审核所需原始记录结构化数据")
    knowledge_doc_ids: Mapped[Optional[list]] = mapped_column(JSON, nullable=True, comment="原始记录知识库文档ID列表")
    created_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[Optional[datetime.datetime]] = mapped_column(DateTime(timezone=True), onupdate=func.now(), nullable=True)

    __table_args__ = (
        Index("ix_original_record_records_report_id", "report_id"),
        Index("ix_original_record_records_created_at", "created_at"),
    )
