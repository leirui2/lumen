"""解码器可预期的失败类型 —— UI 据此给出人话提示，而不是抛栈。"""


class LumenError(Exception):
    """所有可预期错误的基类。"""


class DecoderUnavailable(LumenError):
    """缺依赖/缺描述文件，但文件本身可识别。message 要能直接展示给用户。"""


class UnsupportedFormat(LumenError):
    """认得出格式，但这一版不打算支持。"""
