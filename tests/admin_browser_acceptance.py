"""Site admin acceptance in local Chrome. Usage: python tests/admin_browser_acceptance.py."""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import sys

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


ADMIN = "雾港值班员"
KP = "雾港主持人"
MEMBER = "示例调查员"
INVITEE = "新加入的成员"
ROOM = "雾港档案馆"
SITE = "雾港跑团站"
PASSWORD = "synthetic-browser-fixture"
NEW_PASSWORD = "synthetic-new-browser-fixture"


@contextmanager
def local_server():
    from server import make_server

    with TemporaryDirectory(prefix="byoh-admin-browser-") as temporary:
        with make_server(
            "127.0.0.1", 0, Path(temporary) / "admin-acceptance.sqlite3"
        ) as server:
            db = server.app.db
            _, admin = db.authenticate(ADMIN, PASSWORD, True)
            with db.transaction(True) as connection:
                connection.execute(
                    "UPDATE users SET site_role='admin' WHERE id=?", (admin["id"],)
                )
            for index in range(27):
                db.authenticate(f"分页测试成员 {index:02}", PASSWORD, True)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield f"http://127.0.0.1:{server.server_port}/"
            finally:
                server.shutdown()
                thread.join()


def log_in(page, base, name, password=PASSWORD, register=False):
    page.goto(base)
    if register:
        page.get_by_role("tab", name="注册", exact=True).click()
    page.get_by_label("名字", exact=True).fill(name)
    page.get_by_label("密码", exact=True).fill(password)
    page.get_by_role("button", name="创建账号" if register else "登录", exact=False).click()
    expect(page.get_by_role("heading", name="我的房间")).to_be_visible()


def section(page, name):
    page.get_by_role("navigation", name="管理后台").get_by_role("button", name=name, exact=True).click()
    expect(page.locator("[data-content]")).to_have_attribute("aria-busy", "false")


def find_user(page, name):
    page.get_by_label("搜索账号").fill(name)
    page.get_by_role("button", name="搜索", exact=True).click()
    return page.get_by_role("row").filter(has_text=name)


def manage_user(page, name, action):
    page.get_by_role("button", name=f"管理账号 {name}", exact=True).click()
    page.get_by_role("dialog").get_by_role("button", name=action, exact=True).click()
    confirm(page)


def confirm(page):
    page.get_by_role("dialog").get_by_role("button", name="确认", exact=False).click()


def redeem_token(page, base, token):
    page.goto(base)
    page.get_by_role("button", name="使用重置凭证").click()
    page.get_by_label("重置凭证", exact=True).fill(token)
    page.get_by_label("新密码", exact=True).fill(NEW_PASSWORD)
    page.get_by_role("button", name="保存新密码").click()
    expect(page.get_by_role("heading", name="回到故事里")).to_be_visible()


def only_admin_loads_assets(page, base, requests):
    expect(page.get_by_role("link", name="站点管理")).to_have_count(0)
    assert not any(path.startswith("/admin") or path.startswith("/api/admin") for path in requests), requests
    for target in ("admin", "admin/", "admin.js", "admin.css", "api/admin/dashboard", "api/admin/users"):
        assert page.request.get(base + target).status == 403, target


def verify_width(page, width):
    page.set_viewport_size({"width": width, "height": 900})
    actual = page.evaluate("document.documentElement.scrollWidth")
    assert actual == width, f"{width}px viewport scrolls horizontally to {actual}px"


def acceptance(browser, base, screenshots):
    paths = {}
    errors = []

    def open_page(label):
        page = browser.new_context(viewport={"width": 1440, "height": 950}).new_page()
        page.set_default_timeout(10000)
        paths[label] = []
        page.on("request", lambda request: paths[label].append(request.url.removeprefix(base[:-1])))
        page.on("pageerror", lambda error: errors.append(f"{label}: {error}"))
        return page

    admin, kp, member, anonymous = map(open_page, ("admin", "kp", "member", "anonymous"))
    anonymous.goto(base)
    expect(anonymous.get_by_role("tab", name="登录")).to_be_visible()
    assert anonymous.goto(base + "admin").status in (401, 403)
    assert anonymous.request.get(base + "admin.js").status in (401, 403)
    assert anonymous.request.get(base + "api/admin/dashboard").status == 401
    assert not any(path in ("/admin.js", "/admin.css") for path in paths["anonymous"])

    log_in(kp, base, KP, register=True)
    kp.get_by_label("房间名称").fill(ROOM)
    kp.locator("#create-form").get_by_role("button", name="创建房间").click()
    expect(kp.locator("[data-room-name]")).to_have_text(ROOM)
    room_url = base + "api/rooms/" + kp.url.rsplit("/", 1)[-1]
    assert kp.request.get(room_url).json()["me"]["role"] == "kp"
    kp.goto(base)
    expect(kp.get_by_role("heading", name="我的房间")).to_be_visible()
    only_admin_loads_assets(kp, base, paths["kp"])

    log_in(member, base, MEMBER, register=True)
    only_admin_loads_assets(member, base, paths["member"])
    log_in(admin, base, ADMIN)
    before_entering = paths["admin"][:]
    assert not any(path in ("/admin.js", "/admin.css") for path in before_entering)
    admin.get_by_role("link", name="站点管理").click()
    expect(admin.get_by_role("heading", name="站点管理")).to_be_visible()
    expect(admin.get_by_text("运行正常")).to_be_visible()

    section(admin, "设置")
    admin.get_by_label("站点名称").fill(SITE)
    admin.get_by_label("允许新用户注册").uncheck()
    admin.get_by_role("button", name="保存设置", exact=True).click()
    confirm(admin)
    expect(admin.locator("[data-status]")).to_contain_text("保存设置成功")
    anonymous.goto(base)
    expect(anonymous.get_by_role("tab", name="注册")).to_have_count(0)
    expect(anonymous).to_have_title(f"{SITE} · BYOH")
    assert anonymous.request.post(base + "api/register", data={"name": INVITEE, "password": PASSWORD}).status == 403

    section(admin, "房间")
    room = admin.get_by_role("row").filter(has_text=ROOM)
    expect(room).to_contain_text(KP)
    for width in (820, 740, 390, 320):
        verify_width(admin, width)
    verify_width(admin, 1440)
    admin.get_by_role("button", name=f"封存房间 {ROOM}").click()
    confirm(admin)
    expect(room).to_contain_text("站点已封存")
    assert kp.request.get(room_url).json()["siteArchived"] is True
    admin.get_by_role("button", name=f"解封房间 {ROOM}").click()
    confirm(admin)
    expect(room).to_contain_text("开放")
    assert kp.request.get(room_url).json()["siteArchived"] is False

    section(admin, "账号")
    admin.get_by_role("button", name="下一页").click()
    expect(admin.locator(".admin-pagination")).to_contain_text("第 2 / 2 页")
    verify_width(admin, 320)
    verify_width(admin, 1440)
    row = find_user(admin, MEMBER)
    expect(row).to_contain_text("可登录")
    manage_user(admin, MEMBER, "终止网页登录")
    expect(admin.locator("[data-status]")).to_contain_text("已终止 1 个登录会话")
    assert member.request.get(base + "api/me").json()["user"] is None

    manage_user(admin, MEMBER, "停用账号")
    expect(row).to_contain_text("已停用")
    manage_user(admin, MEMBER, "启用账号")
    expect(row).to_contain_text("可登录")
    manage_user(admin, MEMBER, "签发密码重置凭证")
    expect(admin.get_by_role("heading", name="一次性重置凭证")).to_be_visible()
    reset_token = admin.locator("[data-token]").input_value()
    admin.get_by_role("dialog").get_by_role("button", name="关闭").click()
    expect(admin.locator("[data-token]")).to_have_count(0)
    expect(row).to_contain_text("待重置密码")
    redeem_token(member, base, reset_token)
    log_in(member, base, MEMBER, NEW_PASSWORD)

    admin.get_by_role("button", name="新建成员").click()
    admin.get_by_label("成员名字").fill(INVITEE)
    admin.get_by_role("dialog").get_by_role("button", name="继续").click()
    confirm(admin)
    expect(admin.get_by_role("heading", name="一次性重置凭证")).to_be_visible()
    invite_token = admin.locator("[data-token]").input_value()
    admin.get_by_role("dialog").get_by_role("button", name="关闭").click()
    redeem_token(anonymous, base, invite_token)
    log_in(anonymous, base, INVITEE, NEW_PASSWORD)
    assert anonymous.request.get(base + "api/me").json()["user"]["siteRole"] == "member"

    manage_user(admin, MEMBER, "授予站点管理员")
    expect(row).to_contain_text("站点管理员")
    assert member.request.get(base + "api/me").json()["user"] is None
    log_in(member, base, MEMBER, NEW_PASSWORD)
    member.get_by_role("link", name="站点管理").click()
    expect(member.get_by_text("运行正常")).to_be_visible()
    manage_user(admin, MEMBER, "撤销站点管理员")
    expect(row).to_contain_text("成员")
    expect(member.locator(".admin-shell")).to_have_count(0, timeout=15000)
    expect(member.get_by_role("tab", name="登录")).to_be_visible()
    assert member.request.get(base + "api/admin/dashboard").status == 401
    member.go_back()
    expect(member.locator(".admin-shell")).to_have_count(0)
    assert member.goto(base + "admin").status in (401, 403)

    expect(find_user(admin, ADMIN)).to_contain_text("站点管理员")
    manage_user(admin, ADMIN, "撤销站点管理员")
    expect(admin.get_by_role("alert").filter(has_text="必须保留至少一名可用的站点管理员")).to_be_visible()
    admin.keyboard.press("Escape")

    section(admin, "审计日志")
    expect(admin.get_by_text("更新站点设置", exact=True)).to_be_visible()
    expect(admin.get_by_text("终止网页登录会话", exact=True)).to_be_visible()
    expect(admin.get_by_text("创建账号", exact=True)).to_be_visible()
    page_content = admin.content()
    assert reset_token not in page_content and invite_token not in page_content
    section(admin, "总览")
    expect(admin.get_by_text("运行正常")).to_be_visible()
    admin.screenshot(path=screenshots / "admin-desktop.png", full_page=True, animations="disabled")
    verify_width(admin, 390)
    admin.screenshot(path=screenshots / "admin-mobile.png", full_page=True, animations="disabled")
    admin.get_by_role("link", name="返回大厅").click()
    expect(admin.get_by_role("heading", name="我的房间")).to_be_visible()
    expect(admin.get_by_role("link", name="站点管理")).to_be_visible()
    assert not errors, errors


if __name__ == "__main__":
    output = ROOT / "data" / "qa"
    output.mkdir(parents=True, exist_ok=True)
    with local_server() as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        acceptance(browser, base, output)
        print("Chrome site administrator acceptance passed.")
