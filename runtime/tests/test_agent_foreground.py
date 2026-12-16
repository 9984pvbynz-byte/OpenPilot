"""Real task loop, storage and worker; no real input, apps, model or session."""

from datetime import UTC, datetime, timedelta
from threading import Event

import pytest

from openpilot_runtime.agent.contracts import AgentError
from openpilot_runtime.agent.desktop_route import requires_isolation
from openpilot_runtime.agent.tools import LIST, OPEN_APP
from openpilot_runtime.desktop_activity import DesktopActivity, InputSample
from openpilot_runtime.windows_uia import DesktopError
from test_agent_loop import auto, uid, wait_for, start


@pytest.mark.parametrize("goal", [
    "打开钉钉，不要影响我本机这个桌面的操作", "不要影响我，帮我打开计算器", "在独立桌面打开钉钉",
    "帮我在另一个桌面操作", "在 Windows 子会话里打开钉钉", "别抢我鼠标，帮我填表",
    "请走微软那个模式", "后台帮我打开记事本", "不要在当前桌面操作", "不要打扰我工作，打开钉钉",
    "Open DingTalk without disturbing me", "Use a separate desktop to open Calculator",
    "不要在我现在的桌面上操作", "帮我查文件，我还要继续用电脑", "不要影响到我使用电脑",
    "请在后台执行，别抢焦点", "不要用独立桌面，但也别打扰我", "用微软的那个模式",
    "不要在本机上运行", "别占用我的键盘", "不用占用我电脑", "不要动我的本机桌面",
])
@pytest.mark.parametrize("mode,access", [("manual", "confirm"), ("auto", "full")])
def test_no_fallback_when_goal_requires_isolation(auto, goal, mode, access):
    ctl, desktop = auto
    ctl.loop.wake = lambda _: pytest.fail("Must decide before sampling, planning or using any tool.")
    detail = ctl.create_task(uid(), goal, mode=mode, access=access)
    assert detail["task"]["status"] == "FAILED"
    assert detail["task"]["error"]["code"] == "DESKTOP_ISOLATION_UNAVAILABLE"
    assert not detail["steps"] and not detail["executions"] and not detail["authorizations"] and not desktop.calls


@pytest.mark.parametrize("goal", [
    "打开钉钉", "帮我打开计算器", "对比两份记录", "在本机查看后台管理", "在当前桌面操作",
    "不要使用独立桌面，就用我当前的桌面", "不用独立桌面", "不需要子会话，打开钉钉",
    "别走微软那个模式，在这台电脑上做", "Don't use a separate desktop", "Use the current desktop",
])
def test_current_desktop_is_the_default(goal):
    assert not requires_isolation(goal)


@pytest.fixture
def apps(auto):
    ctl, desktop = auto
    calls = []

    def launch(app_id, *, before_launch, input_stamp=None):
        before_launch()
        calls.append(("open", app_id))
        return {"app_id": app_id, "hwnd": 8, "pid": 9}

    def observe(app_id):
        calls.append(("verify", app_id))
        return {"app_id": app_id, "hwnd": 8, "pid": 9}

    desktop.open_app, desktop.verify_app = launch, observe
    ctl.loop.planner = None  # Any planning request would fail.
    return ctl, desktop, calls


@pytest.mark.parametrize("access", ["confirm", "full"])
def test_local_open_without_model_exact_grant_and_independent_observation(apps, access):
    ctl, _, calls = apps
    command_id = uid()
    created = ctl.create_task(command_id, "帮我打开钉钉", mode="auto", access=access)
    tid = created["task"]["task_id"]
    if access == "confirm":
        detail = wait_for(ctl, tid, "AWAITING_CONFIRMATION")
        grant, = detail["authorizations"]
        assert grant["status"] == "PENDING" and not calls
        assert grant["requested_scope"]["input"] == {"app_id": "dingtalk", "timeout_ms": 4000}
        ctl.decide_authorization(uid(), tid, grant["authorization_id"], "grant")
    result = wait_for(ctl, tid, "COMPLETED")
    assert result["authorizations"][0]["status"] == "CONSUMED"
    assert result["steps"][0]["tool_id"] == OPEN_APP
    assert result["task"]["result"]["evidence"] == {
        "property": "app_window", "fresh": True, "observed": {"app_id": "dingtalk", "hwnd": 8, "pid": 9},
    }
    assert ctl.create_task(command_id, "帮我打开钉钉", mode="auto", access=access) == created
    assert calls == [("open", "dingtalk"), ("verify", "dingtalk")]


def test_denied_manual_and_forged_goals_never_open_apps(apps):
    ctl, _, calls = apps
    tid = start(ctl, "打开计算器")
    grant, = wait_for(ctl, tid, "AWAITING_CONFIRMATION")["authorizations"]
    ctl.decide_authorization(uid(), tid, grant["authorization_id"], "deny")
    assert ctl.get_task(tid)["task"]["status"] == "CANCELLED"
    tid = ctl.create_task(uid(), "打开计算器")["task"]["task_id"]
    with pytest.raises(AgentError) as blocked:
        ctl.prepare_step(uid(), tid, OPEN_APP, {"app_id": "calculator"})
    assert blocked.value.code == "TOOL_BLOCKED"
    ctl.loop.planner = lambda _: (OPEN_APP, {"app_id": "calculator"})
    tid = start(ctl, "不要打开计算器")
    assert not wait_for(ctl, tid, "FAILED")["steps"] and not calls


@pytest.mark.parametrize("scenario", ["other_window", "uncertain"])
def test_unconfirmed_app_is_never_relaunched(apps, scenario):
    ctl, desktop, calls = apps
    if scenario == "other_window":
        desktop.verify_app = lambda app_id: {"app_id": app_id, "hwnd": 8, "pid": 11}
    else:
        launch = desktop.open_app

        def uncertain(*args, **kwargs):
            launch(*args, **kwargs)
            raise DesktopError("APP_OPEN_UNKNOWN", 409, "No matching window.", uncertain=True)

        desktop.open_app = uncertain
    tid = ctl.create_task(uid(), "启动记事本", mode="auto", access="full")["task"]["task_id"]
    detail = wait_for(ctl, tid, "UNKNOWN")
    assert detail["task"]["recovery_required"]
    assert ctl.recover_task(uid(), tid)["task"]["status"] == "UNKNOWN"
    assert calls == [("open", "notepad")]


def test_authorization_expires_during_app_discovery(apps):
    ctl, desktop, calls = apps
    started, release = Event(), Event()
    launch = desktop.open_app

    def delayed(*args, **kwargs):
        started.set()
        assert release.wait(3)
        return launch(*args, **kwargs)

    desktop.open_app = delayed
    tid = ctl.create_task(uid(), "打开计算器", mode="auto", access="full")["task"]["task_id"]
    try:
        assert started.wait(2)
        grant, = ctl.get_task(tid)["authorizations"]
        grant["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        with ctl.store.transaction() as db:
            ctl.store.save(db, "authorizations", grant)
    finally:
        release.set()
    result = wait_for(ctl, tid, "FAILED")
    assert result["task"]["error"]["code"] == "AUTHORIZATION_EXPIRED" and not calls


@pytest.mark.parametrize("interruption", ["cancel", "pause", "input"])
@pytest.mark.parametrize("access", ["full", "confirm"])
def test_interruption_while_checking_installation_never_reuses_consumed_grant(apps, interruption, access):
    ctl, desktop, calls = apps
    started, release = Event(), Event()
    launch = desktop.open_app

    def delayed(app_id, *, before_launch, **kwargs):
        started.set()
        assert release.wait(3)
        if interruption == "input":
            def input_changed():
                raise DesktopError("DESKTOP_INPUT_CHANGED", 409, "New input before launch.")
            before_launch(input_changed)
        return launch(app_id, before_launch=before_launch, **kwargs)

    desktop.open_app = delayed
    tid = ctl.create_task(uid(), "打开计算器", mode="auto", access=access)["task"]["task_id"]
    if access == "confirm":
        grant = wait_for(ctl, tid, "AWAITING_CONFIRMATION")["authorizations"][0]
        ctl.decide_authorization(uid(), tid, grant["authorization_id"], "grant")
    try:
        assert started.wait(2)
        if interruption == "cancel":
            ctl.cancel_task(uid(), tid)
        if interruption == "pause":
            ctl.pause_task(uid(), tid)
    finally:
        release.set()
    interrupted = wait_for(ctl, tid, "CANCELLED" if interruption == "cancel" else "PAUSED")
    assert not interrupted["task"]["recovery_required"] and not calls
    assert interrupted["executions"][0]["executed"] is False
    assert interrupted["authorizations"][0]["status"] == "CONSUMED"
    if interruption == "cancel":
        return
    desktop.open_app = launch
    resumed = ctl.resume_task(uid(), tid)
    old, new = resumed["authorizations"]
    assert old["status"] == "CONSUMED" and old["step_id"] != new["step_id"]
    if access == "confirm":
        assert new["status"] == "PENDING" and not calls
        ctl.decide_authorization(uid(), tid, new["authorization_id"], "grant")
    wait_for(ctl, tid, "COMPLETED")
    assert calls == [("open", "calculator"), ("verify", "calculator")]


@pytest.mark.parametrize("uncertain", [False, True])
def test_pause_after_launch_cannot_repeat_an_attempt(apps, uncertain):
    ctl, desktop, calls = apps
    started, release = Event(), Event()
    launch = desktop.open_app

    def delayed(*args, **kwargs):
        observed = launch(*args, **kwargs)
        started.set()
        assert release.wait(3)
        if uncertain:
            raise DesktopError("APP_OPEN_UNKNOWN", 409, "Window not confirmed.", uncertain=True)
        return observed

    desktop.open_app = delayed
    tid = ctl.create_task(uid(), "打开钉钉", mode="auto", access="full")["task"]["task_id"]
    try:
        assert started.wait(2)
        ctl.pause_task(uid(), tid)
    finally:
        release.set()
    wait_for(ctl, tid, "UNKNOWN" if uncertain else "PAUSED")
    if uncertain:
        with pytest.raises(AgentError) as blocked:
            ctl.resume_task(uid(), tid)
        assert blocked.value.code == "RECOVERY_REQUIRED" and calls == [("open", "dingtalk")]
    else:
        ctl.resume_task(uid(), tid)
        wait_for(ctl, tid, "COMPLETED")
        assert calls == [("open", "dingtalk"), ("verify", "dingtalk")]


def test_open_pauses_even_if_new_input_is_already_idle_by_dispatch(apps):
    ctl, _, calls = apps
    current = InputSample(1, 900)
    ctl.activity = ctl.loop.activity = DesktopActivity(lambda: current)
    begin = ctl.activity.begin

    def change():
        nonlocal current
        current = InputSample(2, 900)
        return begin()

    ctl.activity.begin = change
    tid = ctl.create_task(uid(), "打开钉钉", mode="auto", access="full")["task"]["task_id"]
    paused = wait_for(ctl, tid, "PAUSED")
    assert paused["task"]["error"]["code"] == "DESKTOP_IN_USE"
    assert paused["authorizations"][0]["status"] == "GRANTED" and not paused["executions"] and not calls
    ctl.activity.begin = begin
    ctl.resume_task(uid(), tid)
    wait_for(ctl, tid, "COMPLETED")
    assert calls == [("open", "dingtalk"), ("verify", "dingtalk")]


@pytest.mark.parametrize("sample,reason", [(InputSample(2, 5000), "DESKTOP_IN_USE"),
                                           (None, "DESKTOP_INPUT_UNAVAILABLE")])
@pytest.mark.parametrize("prior", [0, 1])
def test_input_while_model_is_blocked_pauses_before_reply_and_invalidates_view(auto, sample, reason, prior):
    ctl, desktop = auto
    current = InputSample(1, 0)
    ctl.activity = ctl.loop.activity = DesktopActivity(lambda: current)
    started, release = Event(), Event()
    plans = []

    def planner(detail):
        if len(detail["steps"]) < prior:
            return LIST, {"title": "before"}
        if not started.is_set():
            started.set()
            assert release.wait(4)
            return LIST, {"title": "obsolete"}
        plans.append(detail)
        raise AgentError("PLANNER_STOPPED", "Test done.")

    ctl.loop.planner = planner
    tid = start(ctl)
    try:
        assert started.wait(2)
        current = sample
        paused = wait_for(ctl, tid, "PAUSED")
        assert paused["task"]["error"]["code"] == reason
        assert len(paused["steps"]) == prior and not desktop.calls
        current = InputSample(3, 0)
        ctl.resume_task(uid(), tid)
    finally:
        release.set()
    result = wait_for(ctl, tid, "FAILED")
    assert result["task"]["error"]["code"] == "PLANNER_STOPPED"
    assert len(plans) == 1 and len(result["steps"]) == prior
    if prior:
        assert plans[0]["steps"][0]["view_expired"] is True
