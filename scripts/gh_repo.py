"""用已保存的 git 凭据在 GitHub 上建公开仓库（不打印令牌）。

用法：python scripts/gh_repo.py <repo-name>
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

PROXY = "http://127.0.0.1:7897"


def token() -> tuple[str, str]:
    p = subprocess.run(["git", "credential", "fill"],
                       input="protocol=https\nhost=github.com\n\n",
                       capture_output=True, text=True, check=True)
    user = pwd = ""
    for line in p.stdout.splitlines():
        if line.startswith("username="):
            user = line.split("=", 1)[1]
        elif line.startswith("password="):
            pwd = line.split("=", 1)[1]
    if not pwd:
        raise SystemExit("系统凭据里没有 github.com 的令牌")
    return user, pwd


def api(method: str, path: str, tok: str, body: dict | None = None):
    req = urllib.request.Request(
        "https://api.github.com" + path,
        data=json.dumps(body).encode() if body else None,
        headers={"Authorization": f"token {tok}",
                 "Accept": "application/vnd.github+json",
                 "User-Agent": "fuzhen-agent",
                 "Content-Type": "application/json"},
        method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def main() -> None:
    name = sys.argv[1] if len(sys.argv) > 1 else "SE-2026-06-复诊协同智能体"
    os.environ.setdefault("HTTPS_PROXY", PROXY)
    os.environ.setdefault("HTTP_PROXY", PROXY)
    user, tok = token()
    code, me = api("GET", "/user", tok)
    if code != 200:
        raise SystemExit(f"令牌无效或权限不足：{code} {me.get('message')}")
    login = me["login"]
    print("账号：", login)

    code, repo = api("GET", f"/repos/{login}/{urllib.parse.quote(name)}", tok)
    if code == 200:
        print("仓库已存在：", repo["html_url"])
    else:
        code, repo = api("POST", "/user/repos", tok, {
            "name": name,
            "description": "面向银发群体的复诊事项协同办理智能体（2026-2027-1《软件工程学》课程大作业）",
            "private": False,
            "has_issues": True,
            "has_wiki": False,
            "auto_init": False,
        })
        if code != 201:
            raise SystemExit(f"建仓失败：{code} {repo.get('message')}")
        print("已创建：", repo["html_url"])
    print("CLONE_URL:", repo["clone_url"])
    print("HTML_URL:", repo["html_url"])
    print("DEFAULT_BRANCH:", repo.get("default_branch"))


if __name__ == "__main__":
    import urllib.parse  # noqa: PLC0415
    main()