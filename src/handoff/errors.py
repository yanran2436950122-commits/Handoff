"""Handoff 领域异常定义，用于区分可预期的项目、周期与状态错误。"""


class HandoffError(RuntimeError):
    """Handoff 可预期领域错误的基类。

    输入：
        message：可选错误说明，由 RuntimeError 接收。
    输出：
        可被上层捕获并转换为 CLI、MCP 或 Hook 错误信息的异常对象。
    """


class ProjectNotFoundError(HandoffError):
    """表示指定项目 ID 不存在。

    输入：
        message：包含未知项目标识的错误说明。
    输出：
        项目查询失败异常。
    """

    pass


class CycleNotFoundError(HandoffError):
    """表示指定周期 ID 不存在。

    输入：
        message：包含未知周期标识的错误说明。
    输出：
        周期查询失败异常。
    """

    pass


class InvalidTransitionError(HandoffError):
    """表示当前项目或周期状态不允许请求的状态转换。

    输入：
        message：当前状态与期望状态说明。
    输出：
        状态转换拒绝异常。
    """

    pass


class ProjectInactiveError(HandoffError):
    """表示项目处于阻塞或完成终态，不能继续写入新循环。

    输入：
        message：项目当前生命周期状态说明。
    输出：
        非活动项目写入拒绝异常。
    """

    pass


class ActiveCycleError(HandoffError):
    """表示项目已有待规划或待领取周期，不能创建第二个活动周期。

    输入：
        message：现有活动周期信息。
    输出：
        单活动周期约束异常。
    """

    pass


class InvalidReportError(HandoffError):
    """表示 HANDOFF_REPORT 标记、格式或字段校验失败。

    输入：
        message：报告解析或校验失败原因。
    输出：
        报告拒绝异常。
    """

    pass


class IdempotencyConflictError(HandoffError):
    """表示同一幂等键被用于不同报告内容。

    输入：
        message：冲突幂等键及原因。
    输出：
        幂等冲突异常。
    """

    pass


class RepositoryAlreadyBoundError(HandoffError):
    """表示目标仓库已绑定到另一个 Handoff 项目。

    输入：
        message：仓库路径与既有项目标识。
    输出：
        仓库唯一绑定约束异常。
    """

    pass


class ProjectRepositoryMismatchError(HandoffError):
    """表示既有项目被请求迁移到不同仓库。

    输入：
        message：原仓库与目标仓库差异。
    输出：
        项目仓库不可变约束异常。
    """

    pass


class AuthorizationError(HandoffError):
    """表示调用角色没有执行目标能力的权限。

    输入：
        message：角色、能力与拒绝原因。
    输出：
        可由 CLI 或 MCP 安全展示的授权拒绝异常。
    """

    pass


class LeaseConflictError(HandoffError):
    """表示运行时或执行租约正由其他所有者持有。

    输入：
        message：资源、现所有者与租约状态。
    输出：
        可重试的租约竞争异常。
    """

    pass


class AutomationBudgetExceededError(HandoffError):
    """表示无人值守循环已达到不可绕过的执行预算。

    输入：
        message：达到的预算及当前计数。
    输出：
        应使项目安全阻塞的预算异常。
    """

    pass


class ProjectMissionMismatchError(HandoffError):
    """表示既有项目的不可变 goal 被请求改写。

    输入：
        message：项目标识与使命漂移说明。
    输出：
        项目定位保护异常。
    """

    pass
