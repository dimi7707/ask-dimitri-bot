"""The two tables behind the daily question limit (adb-010).

`question_limit_config` holds the cap in force as one row, so an operator changes it with a plain
UPDATE and no redeploy; `id` is pinned to `true` by a CHECK on a primary key, which is what makes a
second row impossible. `daily_question_count` holds one row per calendar day in the configured zone
and is kept forever: at one row a day it doubles as usage history for calibrating the cap.

Neither table has a text column, and nothing here can hold a question.
"""

from datetime import date

from sqlalchemy import CheckConstraint
from sqlmodel import Field, SQLModel


class QuestionLimitConfig(SQLModel, table=True):
    __tablename__ = "question_limit_config"
    __table_args__ = (
        CheckConstraint("id", name="ck_question_limit_config_single_row"),
        CheckConstraint("daily_limit > 0", name="ck_question_limit_config_daily_limit_positive"),
    )

    id: bool = Field(default=True, primary_key=True)
    daily_limit: int


class DailyQuestionCount(SQLModel, table=True):
    __tablename__ = "daily_question_count"
    __table_args__ = (CheckConstraint("count >= 0", name="ck_daily_question_count_count_non_negative"),)

    day: date = Field(primary_key=True)
    count: int
