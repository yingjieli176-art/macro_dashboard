"""Session-bound GitHub App authorization for the shared guide file."""
import base64
import json
import math
import time

import requests

CLIENT_ID = "Iv23li4zORkawDkw5G6V"
FILE_URL = "https://api.github.com/repos/yingjieli176-art/macro_dashboard/contents/static/chart_guides.json"


def authorize(session):
    now = time.monotonic()
    pending = session.get("_guide_login")
    if not pending or pending["until"] <= now:
        response = requests.post("https://github.com/login/device/code",
                                 data={"client_id": CLIENT_ID},
                                 headers={"Accept": "application/json"}, timeout=12)
        response.raise_for_status()
        payload = response.json()
        pending = dict(code=payload["device_code"], display=payload["user_code"],
                       until=now + payload["expires_in"], interval=payload["interval"],
                       after=now + payload["interval"])
        session["_guide_login"] = pending
    if now >= pending["after"]:
        pending["after"] = now + pending["interval"]
        response = requests.post("https://github.com/login/oauth/access_token", data={
            "client_id": CLIENT_ID, "device_code": pending["code"],
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        }, headers={"Accept": "application/json"}, timeout=12)
        response.raise_for_status()
        result = response.json()
        if result.get("access_token"):
            session.pop("_guide_login", None)
            session["_guide_access"] = result["access_token"]
            return None
        if result.get("error") == "slow_down":
            pending["interval"] += 5
            pending["after"] = now + pending["interval"]
        elif result.get("error") != "authorization_pending":
            session.pop("_guide_login", None)
            return {"message": "授权已取消或过期，请重新保存"}
    return {"code": pending["display"], "message": "在 GitHub 完成授权后，点击「确认并保存」。"}


def save_guides(session, key, event):
    draft = event.get("draft")
    if not isinstance(draft, list) or len(draft) > 100:
        return {"message": "每张图最多保存 100 条参考线"}
    for line in draft:
        if (not isinstance(line, dict) or set(line) != {"name", "mode", "value"}
                or not isinstance(line["name"], str) or not 0 < len(line["name"]) <= 200
                or line["mode"] not in ("percent", "fixed")
                or type(line["value"]) not in (float, int) or abs(line["value"]) > 1e100 or not math.isfinite(line["value"])
                or (line["mode"] == "percent" and not 0 <= line["value"] <= 100)):
            return {"message": "参考线数据无效，请核对"}
    try:
        if not session.get("_guide_access"):
            prompt = authorize(session)
            if prompt:
                return prompt
        headers = {"Authorization": "Bearer " + session["_guide_access"],
                   "Accept": "application/vnd.github+json"}
        response = requests.get(FILE_URL, params={"ref": "main"}, headers=headers, timeout=15)
        response.raise_for_status()
        file = response.json()
        charts = json.loads(base64.b64decode(file["content"]))
        existing = charts.get(key, [])
        if existing == draft:
            return {"saved": True}
        if existing != event.get("original"):
            return {"message": "其他人已更新此图，请刷新核对后再保存"}
        if draft:
            charts[key] = draft
        else:
            charts.pop(key, None)
        content = (json.dumps(charts, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
        response = requests.put(FILE_URL, json={
            "branch": "main", "sha": file["sha"],
            "message": "Update chart guides: " + key,
            "content": base64.b64encode(content).decode(),
        }, headers=headers, timeout=20)
        response.raise_for_status()
        return {"saved": True}
    except requests.HTTPError as error:
        status = error.response.status_code
        if status in (401, 403, 404):
            session.pop("_guide_access", None)
            return {"message": "请确认 GitHub 账号有仓库写权限，再重新授权保存"}
        return {"message": f"GitHub 返回 {status}，请重试保存"}
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return {"message": "未确认保存结果，请重试，已保留草稿"}
