"""Decide the required desktop from the original request, before any planning."""

import re
from unicodedata import normalize


# Ignore a negated mode name only, never a separate non-interference clause.
_MODE = (
    r"(?:(?:独立|隔离|单独|另一个|另外一个|第二个|虚拟|远程)的?(?:桌面|会话|操作环境)"
    r"|子会话|子桌面|画中画模式|(?:微软|windows)的?(?:那个)?(?:模式|方案)"
    r"|(?:isolated|separate|child|independent|virtual|remote)(?:desktop|session))"
)
_DECLINED = re.compile(
    r"(?:(?:不要|不用|不需要|无需|不必|别|不|禁止)(?:再)?(?:开启|使用|用|走|切到|切换到|在)?"
    r"|(?:don['’]?t|donot|no)(?:use|need|runin)?(?:an?|the)?)" + _MODE
)
_LOCAL = r"(?:我的?|本人|用户)?(?:这个|现在的?|这台)?(?:本机|当前|主|前台|本地)?的?(?:桌面|屏幕|会话|电脑|键鼠|键盘|鼠标|焦点)"
_NO = r"(?:不要|不能|别|不想|避免|不|无须|无需|禁止|不可|不用|尽量不)(?:再|会|要|去)?"
_ISOLATED = re.compile(
    _MODE
    + rf"|{_NO}(?:用|使用|在|占用|动|碰|操作|控制|切到)(?:{_LOCAL}|我的?本机|本机)"
    + rf"|{_NO}(?:影响|干扰|打扰|妨碍|打断|占用|抢占?|接管|切换)"
    r"到?(?:我|本人|用户|现在|这台|这个|电脑|本机|当前|主桌面|桌面|屏幕|键鼠|键盘|鼠标|焦点|前台|正常使用|工作|操作)"
    r"|(?:不要|别|不|不想被)(?:打扰|干扰)(?:$|[,。.!])"
    r"|我(?:还要|要|得|需要)(?:同时|继续)?(?:用|使用|操作)(?:这台)?电脑"
    r"|后台(?:帮我|为我)?(?:执行|操作|运行|处理|完成|打开|启动)"
    r"|(?:without|don['’]?t|donot)(?:disturb|affect|interfer|interrupt|(?:take|taking|use|using)(?:my|thecurrent))"
    r"|(?:run|doit|work|operate|open)inthebackground"
)


def requires_isolation(goal: str) -> bool:
    text = "".join(normalize("NFKC", goal).casefold().split())
    return _ISOLATED.search(_DECLINED.sub(",", text)) is not None
