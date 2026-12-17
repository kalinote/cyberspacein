"""仅输出已知的采集失败分类，不转发异常原文、请求地址和响应内容。"""

import json
import re


MESSAGES = {
    "budget": "站点请求额度已耗尽，请减少页数或检查重复请求和跳转。",
    "list_budget": "模板请求预算已用尽，无法继续翻页。请降低页数上限或调整预算。",
    "detail_budget": "剩余预算不足以获取本页全部详情，尚未请求本页详情。请调整每页条数或预算。",
    "pagination": "分页字段或地址异常，请核对游标、结束标志的路径与类型及翻页地址。",
    "listing": "列表结构异常，请检查 JSON 格式、数组路径和必填字段。",
    "detail": "详情提取失败，请核对标题和正文选择器及详情样本。",
    "sample": "缺少匹配的离线响应，请核对请求地址、分页参数和样本。",
    "comparison": "文章对照未通过，请核对列表页顺序、漏采和字段预期。",
    "access": "请求地址或跳转不符合站点约束，请核对授权域名及链接。",
    "network": "站点请求失败，请检查连接、超时及响应状态。",
    "proxy": "固定代理连接失败，请检查执行容器到代理的连通性和 HTTPS 隧道支持。",
    "output": "采集输出不符合协议，请核对记录类型和必填字段。",
    "setup": "采集器初始化失败，请核对清单、采集模式和输入配置。",
    "unknown": "采集逻辑执行失败，请核对采集器实现与样本结构。",
}


def failure_code(exc: Exception) -> str:
    """将受控错误映射为稳定分类，未知错误只给出通用提示。

    Args:
        exc: 采集期间捕获的异常。
    Returns:
        可在运行结果和离线审核报告中使用的分类。
    """
    if isinstance(exc, json.JSONDecodeError):
        return "listing"
    if isinstance(exc, OSError):
        return "network"
    if type(exc) is not ValueError or len(exc.args) != 1 or type(exc.args[0]) is not str:
        return "unknown"
    text = exc.args[0]
    if text.startswith("站点请求预算耗尽"):
        return "budget"
    if re.fullmatch(r"请求预算 [0-9]+ 次已用尽，无法读取第 [0-9]+ 页", text):
        return "list_budget"
    if re.fullmatch(r"第 [0-9]+ 页需 [0-9]+ 次详情请求，预算仅余 [0-9]+ 次", text):
        return "detail_budget"
    if text.startswith(("分页结束字段", "下一页游标", "游标路径", "翻页地址", "重定向次数")):
        return "pagination"
    if text.startswith(
        ("文章数组", "文章缺少必要字段", "列表选择器", "新闻列表", "频道列表", "接口响应必须")
    ):
        return "listing"
    if text in ("详情页未匹配标题或正文", "未匹配独立的详情标题与正文"):
        return "detail"
    if text.startswith(("缺少离线", "缺少图片样本", "接口样本", "表单样本", "离线文章预期")):
        return "sample"
    if text == "离线文章对照未通过":
        return "comparison"
    if text.startswith(("请求目标", "禁止跨站", "站点地址不允许", "JSON 请求禁止重定向")):
        return "access"
    if text.startswith("站点响应异常"):
        return "network"
    if text == "固定采集代理连接失败":
        return "proxy"
    if text.endswith("不符合协议"):
        return "output"
    return "unknown"
