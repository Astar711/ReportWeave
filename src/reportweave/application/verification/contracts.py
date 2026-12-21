"""候选回答的核验决策。仅向模型反馈缺项，审计事件只发状态。"""

from typing import Literal, Self

from pydantic import Field, model_validator

from reportweave.domain.requirements import Contract, Text


class VerificationIssue(Contract):
    """描述一个核验问题，指出缺项，保留 Agent 选择补查方式的空间。"""

    code: Text  # 问题类别，供程序识别，例如 missing_evidence。
    message: Text  # 具体缺项，例如“缺少 2024 年营业收入的出处”。


class VerificationResult(Contract):
    """一次核验的结论，Loop 据此放行、反馈补查或终止。"""

    status: Literal["pass", "repair", "reject"]
    issues: tuple[VerificationIssue, ...] = Field(default=(), max_length=256)

    @model_validator(mode="after")
    def consistent(self) -> Self:
        """检查核验状态与问题列表是否一致。"""
        # 两边同真表示通过却有问题，同假表示未通过却没有原因。
        if (self.status == "pass") == bool(self.issues):
            raise ValueError("通过时无缺项，补查或拒绝必须提供原因")
        return self

    @classmethod
    def problem(cls, code: str, message: str, *, reject: bool = False) -> Self:
        """创建只含一个问题的结果，默认允许补查。"""
        # cls 指调用此方法的类，直接构造并返回经过校验的实例。
        return cls(status="reject" if reject else "repair",
                   issues=(VerificationIssue(code=code, message=message),))
