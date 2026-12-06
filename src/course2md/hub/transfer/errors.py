"""互传错误类型：按原因分子类，由接口层决定 HTTP 状态码，业务层不携带 HTTP 概念。"""

from __future__ import annotations

from ...errors import Course2mdError


class TransferError(Course2mdError):
    """Hub 间传输的请求本身无法执行：地址、参数或安全边界不允许。

    按原因分成子类，由接口层决定 HTTP 状态码，业务层不携带 HTTP 概念。
    """


class TransferDenied(TransferError):
    """本 Hub 的策略不允许当前用户发起这次互传（例如服务器形态下普通用户访问内网地址）。"""


class PeerHubError(TransferError):
    """对端 Hub 不可达、拒绝了请求或返回了异常数据。

    对端的 401/403/404 不能原样回给浏览器：网页把 401 当作本 Hub 登录失效，会直接退出登录。
    """
