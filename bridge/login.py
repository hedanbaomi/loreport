"""Explicit per-user login registration. Never called by setup or resume."""

from __future__ import annotations

import ctypes
import hashlib
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

from . import client, device

MARKER = "Loreport per-user bridge: "


def _user_file(name, command):
    if sys.platform == "darwin":
        path = Path.home() / "Library" / "LaunchAgents" / (name + ".plist")
        data = plistlib.dumps(
            {"Label": name, "ProgramArguments": command, "RunAtLoad": True}
        )
    elif sys.platform.startswith("linux"):
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        if not base.is_absolute():
            raise client.BridgeError("XDG_CONFIG_HOME 必须是绝对目录。")
        path = base / "autostart" / (name + ".desktop")

        def quote(arg):
            # Escape desktop-entry string syntax separately from Exec quoting.
            value = re.sub(r'(["\x60$\\])', r"\\\1", arg).replace("%", "%%")
            return '"' + value.replace("\\", "\\\\") + '"'

        args = " ".join(quote(s) for s in command)
        data = (
            "[Desktop Entry]\nType=Application\nName=Loreport\nTerminal=false\n"
            f"X-Loreport-Id={name}\nExec={args}\n"
        ).encode()
    else:
        raise client.BridgeError("此平台没有可用的登录任务实现。")
    return path, data


def _xml(name, command, sid):
    task = ET.Element(
        "Task",
        version="1.2",
        xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task",
    )
    info = ET.SubElement(task, "RegistrationInfo")
    ET.SubElement(info, "Description").text = MARKER + name
    trigger = ET.SubElement(ET.SubElement(task, "Triggers"), "LogonTrigger")
    ET.SubElement(trigger, "UserId").text = sid
    principal = ET.SubElement(
        ET.SubElement(task, "Principals"), "Principal", id="owner"
    )
    ET.SubElement(principal, "UserId").text = sid
    ET.SubElement(principal, "LogonType").text = "InteractiveToken"
    ET.SubElement(principal, "RunLevel").text = "LeastPrivilege"
    settings = ET.SubElement(task, "Settings")
    for key, value in (
        ("MultipleInstancesPolicy", "IgnoreNew"),
        ("DisallowStartIfOnBatteries", "false"),
        ("StopIfGoingOnBatteries", "false"),
        ("ExecutionTimeLimit", "PT0S"),
    ):
        ET.SubElement(settings, key).text = value
    executable = ET.SubElement(ET.SubElement(task, "Actions", Context="owner"), "Exec")
    ET.SubElement(executable, "Command").text = command[0]
    ET.SubElement(executable, "Arguments").text = subprocess.list2cmdline(command[1:])
    return ET.tostring(task, encoding="utf-16", xml_declaration=True)


def _windows(action, name, command):
    buf = ctypes.create_unicode_buffer(32768)
    if not 0 < ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf)) < len(buf):
        raise client.BridgeError("无法定位系统任务计划工具。")

    def run(exe, *args):
        return subprocess.run(
            [str(Path(buf.value) / exe), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    result = run("whoami.exe", "/user", "/fo", "csv", "/nh")
    sid = re.search(rb"S-1-[0-9-]+", result.stdout)
    if result.returncode or not sid:
        raise client.BridgeError("无法确认当前用户。")
    sid = sid[0].decode("ascii")
    name += "." + hashlib.sha256(sid.encode()).hexdigest()[:16]
    query = run("schtasks.exe", "/Query", "/TN", name, "/XML")
    present = not query.returncode
    needs_update = False
    if present:
        try:
            tree = ET.fromstring(query.stdout)
            if (
                tree.findtext(".//{*}Description") != MARKER + name
                or tree.findtext(".//{*}Principal/{*}UserId") != sid
            ):
                raise ValueError()
        except (ET.ParseError, ValueError):
            raise client.BridgeError("同名任务不属于当前设备，已停止。") from None
        if action == "enable":
            actions = tree.findall(".//{*}Actions/*")
            execs = tree.findall(".//{*}Actions/{*}Exec")
            desired_args = subprocess.list2cmdline(command[1:])
            needs_update = (
                len(actions) != 1
                or len(execs) != 1
                or execs[0].findtext("{*}Command") != command[0]
                or execs[0].findtext("{*}Arguments") != desired_args
            )
    if action == "enable" and (not present or needs_update):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "task.xml"
            path.write_bytes(_xml(name, command, sid))
            create_args = ("/Create", "/F") if present else ("/Create",)
            result = run("schtasks.exe", *create_args, "/TN", name, "/XML", str(path))
    elif action == "disable" and present:
        result = run("schtasks.exe", "/Delete", "/TN", name, "/F")
    else:
        return present
    if result.returncode:
        raise client.BridgeError("无法更改当前用户的登录任务。")
    return action == "enable"


def configure(exchange, action, launcher, bundle):
    root = device.device_root(exchange)
    if action == "enable":
        if not bundle or not Path(bundle).is_absolute():
            raise client.BridgeError("登录任务须使用下载并校验过的持久安装包。")
        if not (root / device.PROFILE).is_file():
            raise client.BridgeError("登录恢复仅适用于已选择安全存储的设备。")
        device.read_profile(root)
    name = "org.loreport.bridge." + root.name
    command = [*launcher, "resume", "--foreground", "--exchange", str(exchange)]
    if any(any(ord(c) < 32 for c in arg) for arg in command):
        raise client.BridgeError("登录参数包含无效字符。")
    if os.name == "nt":
        windowless = Path(command[0]).with_name("pythonw.exe")
        if windowless.is_file():
            command[0] = str(windowless)
        enabled = _windows(action, name, command)
    else:
        path, content = _user_file(name, command)
        client.check_path(path, file=True)
        enabled = path.is_file()
        if enabled:
            raw = path.read_bytes()
            if sys.platform == "darwin":
                owned = plistlib.loads(raw).get("Label") == name
            else:
                owned = ("X-Loreport-Id=" + name).encode() in raw.splitlines()
            if not owned:
                raise client.BridgeError("同名启动文件不属于当前设备。")
        if action == "enable":
            with client.atomic_file(path, binary=True) as out:
                out.write(content)
            enabled = True
        elif action == "disable" and enabled:
            client.remove_file(path)
            enabled = False
    return {"ok": True, "loginEnabled": enabled}
