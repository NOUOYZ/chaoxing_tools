# -*- coding: utf-8 -*-
"""学习通（超星）作业工具 —— 单文件版

原先是 6 个模块（server / cx_bank / cx_hw / cx_solve / cx / login），
2026-10-22 合并为本文件，功能与调用方式完全不变。

包含：
  HTTP 层      session / cookie / 课程列表 / 待办解析
  本地题库     ans_bank.json 的读写与检索
  作业读写     读题、表单构造、提交、标准答案、详情、重做
  作答引擎     计划生成、控分、文本匹配、批量应用
  CLI          cx.py 的 11 个子命令
  登录/Cookie  Via 数据库读取、CDP 浏览器抓取、手动导入、账号归档

用法不变：
  python3 cx.py <子命令> [参数]
  python3 cx.py login <子命令>   # 登录相关（原 login.py）
"""

import argparse
import base64
import hashlib
import html as html_lib
import json
import os
import random
import re
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import time
from urllib.parse import parse_qs

import requests
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

# Windows 下 stdout 被管道/重定向时默认可能是 GBK（cp936），
# 直接 print「✅/❌」会抛 UnicodeEncodeError，导致 agent 捕获输出时命令崩溃。
# 保留原编码，只把无法编码的字符替换掉（中文不受影响），避免异常。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))

# 运行时数据分目录保存（仿智慧树结构）：
#   cookies/  登录凭证（cookies.json + accounts/）
#   data/     题库与中间产物（ans_bank.json / plan.json / inbox.json / prompt.json）
COOKIE_DIR = os.path.join(HERE, "cookies")
DATA_DIR = os.path.join(HERE, "data")
for _d in (COOKIE_DIR, DATA_DIR):
    os.makedirs(_d, exist_ok=True)


# ====================================================================
# 来自 server.py —— HTTP 层
# ====================================================================

COOKIE_FILE = os.path.join(COOKIE_DIR, "cookies.json")
KEY_AES = b"u2oh6Vu^HWe4_AES"
UA_DESKTOP = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126 Safari/537.36")


# ---------------- 写操作互斥锁（防并发 / 快速连点） ----------------
# apply / redo / login* 这类会写 cookies 或提交答案的命令，用 O_EXCL 文件锁互斥。
# 锁文件遗留（进程被强杀）超过 LOCK_STALE_SEC 会自动清掉。
LOCK_FILE = os.path.join(DATA_DIR, ".cx.lock")
LOCK_STALE_SEC = 1800


def _lock_owner():
    try:
        return open(LOCK_FILE, encoding="utf-8").read().strip()
    except Exception:
        return ""


def _acquire_lock(name="write"):
    """创建写锁。成功返回 True；已有其他进程持锁返回 False。"""
    try:
        if os.path.exists(LOCK_FILE):
            try:
                age = time.time() - os.path.getmtime(LOCK_FILE)
            except Exception:
                age = 0
            if age > LOCK_STALE_SEC:
                os.remove(LOCK_FILE)
            else:
                print("❌ 另一个 cx.py 正在执行写操作（%.0f 秒前，%s）。"
                      % (age, _lock_owner() or "无信息"))
                print("   请等它结束；若确认没有进程在跑，删除 %s 后重试。"
                      % LOCK_FILE)
                return False
        fd = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        msg = "pid=%d cmd=%s time=%s\n" % (
            os.getpid(), name, time.strftime("%Y-%m-%d %H:%M:%S"))
        os.write(fd, msg.encode("utf-8"))
        os.close(fd)
        return True
    except FileExistsError:
        print("❌ 另一个 cx.py 正在执行写操作，已中止（防重复提交）。")
        return False
    except Exception as e:
        # 锁系统本身失败不应阻断正常使用
        print("⚠️ 创建写锁失败（继续执行）: %s" % str(e)[:80])
        return True


def _release_lock():
    try:
        os.remove(LOCK_FILE)
    except Exception:
        pass


def _write_locked(fn):
    """给写命令加互斥锁；被占用时返回 exit code 9。"""
    def wrapper(args):
        if not _acquire_lock(fn.__name__):
            return 9
        try:
            return fn(args)
        finally:
            _release_lock()
    wrapper.__name__ = fn.__name__
    return wrapper


def aes_enc(text: str) -> str:
    cipher = AES.new(KEY_AES, AES.MODE_CBC, KEY_AES)
    return base64.b64encode(cipher.encrypt(pad(text.encode(), 16))).decode()


def load_account():
    """Return (phone, password). Env vars win; else parse an account markdown file."""
    phone, pwd = os.environ.get("XT_PHONE"), os.environ.get("XT_PASSWORD")
    if phone and pwd:
        return phone, pwd
    path = os.environ.get("XT_ACCOUNT_FILE") or os.path.join(
        os.path.dirname(HERE), "账号信息.md")
    txt = open(os.path.normpath(path), encoding="utf-8").read()
    phone = re.search(r"账号（手机号）\s*\|\s*(\d+)", txt)
    pwd = re.search(r"密码\s*\|\s*(\S+)", txt)
    if not phone or not pwd:
        raise RuntimeError(
            "no account: set XT_PHONE/XT_PASSWORD or XT_ACCOUNT_FILE "
            "(markdown with '账号（手机号） | ...' and '密码 | ...' rows)")
    return phone.group(1), pwd.group(1)


_session = None


def new_session():
    s = requests.Session()
    s.trust_env = False  # chaoxing is domestic; a dead local proxy must not interfere
    s.headers.update({"User-Agent": UA_DESKTOP})
    if os.path.exists(COOKIE_FILE):
        try:
            jar = json.load(open(COOKIE_FILE, encoding="utf-8"))
            for dom, cookies in jar.items():
                for k, v in cookies.items():
                    s.cookies.set(k, v, domain=dom)
        except Exception:
            pass
    return s


def save_cookies(s):
    jar = {}
    for c in s.cookies:
        jar.setdefault(c.domain, {})[c.name] = c.value
    json.dump(jar, open(COOKIE_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def robust(s, method, url, tries=4, **kw):
    """mooc1-1.chaoxing.com often RSTs the first connection; retry wins."""
    last = None
    for i in range(tries):
        try:
            return getattr(s, method)(url, timeout=30, **kw)
        except Exception as e:
            last = e
            time.sleep(1.2 * (i + 1))
    raise last


def logged_in(s) -> bool:
    """判断 cookie 是否仍然有效。

    不要用 i.chaoxing.com/base —— 该地址即使是完全有效的登录态，
    也会 302 到 passport2.chaoxing.com/logout.html，会误判成"未登录"，
    进而让 ensure_session() 去走账号密码登录（而没有保存密码）。
    正确做法是打业务 API，看它是否真的返回数据。
    """
    try:
        r = robust(s, "get",
                   "https://mooc1-api.chaoxing.com/mycourse/backclazzdata"
                   "?view=json&rss=1",
                   allow_redirects=False)
        if r.status_code in (301, 302, 303, 307, 308):
            return False
        data = r.json()
        return data.get("result") == 1
    except Exception:
        return False


def ensure_session():
    global _session
    if _session is not None and logged_in(_session):
        return _session
    if _session is None:
        _session = new_session()
    if not logged_in(_session):
        phone, pwd = load_account()
        _session.get("https://passport2.chaoxing.com/login", timeout=20)
        r = _session.post("https://passport2.chaoxing.com/fanyalogin", data={
            "fid": "-1", "uname": aes_enc(phone), "password": aes_enc(pwd),
            "refer": "http%3A%2F%2Fi.mooc.chaoxing.com",
            "t": "true", "forbidotherlogin": "0", "validate": "",
            "doubleFactorLogin": "0", "independentId": "0", "independentNameId": "0",
        }, timeout=20)
        if r.json().get("status") is not True:
            raise RuntimeError("login failed: " + r.text[:150])
        save_cookies(_session)
    return _session


def list_courses(s):
    r = robust(s, "post", "https://mooc1-1.chaoxing.com/visit/courselistdata",
               data={"courseType": "1", "courseFolderId": "0",
                     "courseFolderSize": "-1", "digest": "_all"})
    out = []
    for chunk in r.text.split('<li class="course ')[1:]:
        cid = re.search(r'courseId="(\d+)"', chunk)
        clz = re.search(r'clazzId="(\d+)"', chunk)
        pid = re.search(r'personId="(\d+)"', chunk)
        name = re.search(r'title="([^"]{2,60})"', chunk)
        if cid and clz:
            out.append({"courseId": cid.group(1), "clazzId": clz.group(1),
                        "cpi": pid.group(1) if pid else "",
                        "name": (name.group(1) if name else "?").strip()})
    return out


def parse_work_list(html):
    """Parse the MOBILE homework list page (mooc1-api /stu-work).

    Each item looks like:
      <li onclick="goTask(this);" data="https://mooc1-api.chaoxing.com/mooc-ans/
        android/mtaskmsgspecial?taskrefId=300000004&...&enc_task=xxx"> ... </li>
    Where taskrefId == workId.  No stuenc/enc is needed on this endpoint.
    """
    items = []
    for m in re.finditer(r'<li[^>]*data="([^"]+)"[^>]*>(.*?)</li>', html, re.S):
        url, body = m.group(1), m.group(2)
        plain = re.sub(r'<[^>]+>', '\n', body)
        parts = [x.strip() for x in re.split(r'\n+', plain) if x.strip()]
        title   = parts[0] if parts else "?"
        status  = "?"
        remain  = ""
        for x in parts[1:]:
            if x.startswith("剩余"):
                remain = x
            elif x in ("已完成", "未交", "待批阅", "已批阅", "已过期", "待完成"):
                status = x
            elif status == "?" and ("完成" in x or "交" in x or "批阅" in x):
                status = x
        wid    = re.search(r'(?:taskrefId|workId)=(\d+)', url)
        entask = re.search(r'enc_task=([0-9a-zA-Z]+)', url)
        aval   = re.search(r'aria-label="([^"]*)"', body)
        # 关键：这个接口是「全部待办」，不按 courseId 过滤。
        # 每条作业真正属于哪门课，只能从 data URL 里读出来。
        # 不取的话，调用方会以为「每门课都有这两份作业」（实测踩过）。
        ucid   = re.search(r'[?&]courseId=(\d+)', url)
        uclz   = re.search(r'[?&]clazzId=(\d+)', url)
        items.append({
            "title":      title,
            "status":     status,
            "remaining":  remain,
            "workId":     wid.group(1) if wid else "",
            "enc_task":   entask.group(1) if entask else "",
            "courseId":   ucid.group(1) if ucid else "",
            "classId":    uclz.group(1) if uclz else "",
            "detail_url": url,
            "raw_label":  aval.group(1) if aval else "",
        })
    return items


def fetch_all_pending(s):
    """取「所有课程的待办作业」——不带 courseId 请求一次即可。

    页面里每条作业都带自己的 courseId/clazzId，按它归位。
    """
    r = robust(s, "get",
               "https://mooc1-api.chaoxing.com/mooc-ans/work/stu-work",
               params={"ut": "s"},
               headers={"X-Requested-With": "com.chaoxing.mobile",
                        "Referer": "https://mooc1-api.chaoxing.com/"})
    return parse_work_list(r.text)


def select_pending_work(pending, course_name, work_title="", name_of=None):
    """按课程名/作业名选择待办；同名多份时优先未完成，再取最新 workId。

    返回 (item, error_message)。供 cx.py 命令行和 App bridge 共用。
    """
    def cname(it):
        if callable(name_of):
            return name_of(it) or ""
        if isinstance(name_of, dict):
            return name_of.get(str(it.get("courseId")), "") or (it.get("courseName") or "")
        return it.get("courseName") or ""

    course_name = (course_name or "").strip()
    work_title = (work_title or "").strip()
    exact = [it for it in pending if cname(it) == course_name]
    cands = exact or [it for it in pending if course_name and course_name in cname(it)]
    if not cands:
        names = "、".join(sorted({cname(it) for it in pending if cname(it)}))
        return None, "没找到课程「%s」。可选：%s" % (course_name, names or "无")
    if work_title:
        exact_t = [it for it in cands if (it.get("title") or "").strip() == work_title]
        cands = exact_t or [it for it in cands if work_title in (it.get("title") or "")]
    if not cands:
        names = "、".join(it.get("title") or "" for it in pending)
        return None, "没找到作业「%s」。可选：%s" % (work_title, names or "无")

    def status(it):
        return (it.get("status") or "").strip()

    if len(cands) > 1:
        active = [it for it in cands if status(it) not in ("已完成", "已批阅", "已过期")]
        if active:
            cands = active
    if len(cands) > 1:
        preferred = [it for it in cands if status(it) in ("未交", "待完成", "未完成")]
        if preferred:
            cands = preferred
    if len(cands) > 1:
        def wid(it):
            try:
                return int(str(it.get("workId") or "0"))
            except ValueError:
                return 0
        cands = sorted(cands, key=wid, reverse=True)[:1]
    return cands[0], ""

def fetch_work_list(s, c):
    """Mobile homework list. Works without stuenc/enc — that pair belongs to the
    PC endpoint (mooc1.chaoxing.com/mooc2/work/list), which needs a browser."""
    r = robust(s, "get",
               "https://mooc1-api.chaoxing.com/mooc-ans/work/stu-work",
               params={"courseId": c["courseId"], "classId": c["clazzId"], "ut": "s"},
               headers={"X-Requested-With": "com.chaoxing.mobile",
                        "Referer": "https://mooc1-api.chaoxing.com/"})
    return parse_work_list(r.text)


# ====================================================================
# 来自 cx_bank.py —— 本地题库
# ====================================================================

BANK_FILE = os.path.join(DATA_DIR, "ans_bank.json")
BANK_WRITE_LOCK = threading.Lock()


def _norm(s):
    """题干归一化：去掉空白、标点、括号占位，便于匹配"""
    s = re.sub(r"[\s\u3000]+", "", s or "")
    s = s.replace("（", "(").replace("）", ")")
    s = re.sub(r"[(（]\s*[)）]", "( )", s)
    s = re.sub(r"[，。、；：？！,.;:?!\"'“”‘’《》<>【】\[\]]", "", s)
    return s.lower()


def load_bank():
    if not os.path.exists(BANK_FILE):
        return {}
    try:
        return json.load(open(BANK_FILE, encoding="utf-8"))
    except Exception:
        return {}


def save_bank(bank):
    try:
        json.dump(bank, open(BANK_FILE, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        return True
    except Exception:
        return False


def search_local(stem, bank=None):
    """本地题库命中"""
    bank = bank if bank is not None else load_bank()
    k = _norm(stem)
    if not k:
        return None
    # 完全匹配
    for kk, v in bank.items():
        if kk == k:
            return {"answer": v.get("answer"), "source": "local",
                    "conf": 100, "raw": v}
    # 包含匹配（题干较长时，前 40 字相同即认为命中）
    if len(k) >= 20:
        head = k[:40]
        for kk, v in bank.items():
            if kk.startswith(head) or kk[:40] == head:
                return {"answer": v.get("answer"), "source": "local",
                        "conf": 85, "raw": v}
    return None


def search_chaoxing(s, stem, options, timeout=15):
    """站内题库搜索（mooc1 的题目检索接口）
    注意：该接口不一定对所有学校开放，失败就返回 None，交给上层降级。
    """
    try:
        url = "https://mooc1-api.chaoxing.com/mooc-ans/mooc2/search"
        q = _norm(stem)[:60]
        if not q:
            return None
        r = s.get(url, params={"q": q, "type": "question"}, timeout=timeout,
                  headers={"X-Requested-With": "com.chaoxing.mobile",
                           "Referer": "https://mooc1-api.chaoxing.com/"})
        if r.status_code != 200:
            return None
        txt = r.text
        if not txt or len(txt) < 50:
            return None
        # 在返回内容里找「正确答案」标记
        m = re.search(r"正确答案[:：]\s*([A-D,，\s]{1,10})", txt)
        if not m:
            return None
        raw = re.sub(r"[,，\s]+", ",", m.group(1)).strip(",")
        letters = [x for x in raw.split(",") if x]
        if not letters:
            return None
        # 校验字母都在选项里
        valid = set(o["choice"] for o in options)
        if not all(x in valid for x in letters):
            return None
        return {"answer": ",".join(letters), "source": "chaoxing",
                "conf": 90, "raw": {"q": q}}
    except Exception:
        return None


def lookup(s, stem, options, use_chaoxing=True):
    """统一入口：先本地，再站内搜索。都没有返回 None"""
    bank = load_bank()
    r = search_local(stem, bank)
    if r:
        return r
    if use_chaoxing:
        r = search_chaoxing(s, stem, options)
        if r:
            return r
    return None


def remember(stem, answer, source="ai", conf=0, texts=None,
             course_id="", work_id="", course_name="", work_title=""):
    """把一次作答记进本地题库，下次同题直接命中。

    texts：答案对应的**选项文本**列表。有它就能在 randomOptions
    （选项乱序）时按文本重新定位，比只存字母可靠得多。

    保护规则：已有记录的置信度更高时，不被低置信度的来源覆盖。
    """
    bank = load_bank()
    k = _norm(stem)
    if not k or not answer:
        return False

    old = bank.get(k)
    if old:
        old_conf = old.get("conf") or 0
        # 已有文本、且置信度**严格高于**新记录 -> 保留；
        # 相等时允许覆盖，否则一旦题库存了错答案就再也改不回来。
        if old.get("texts") and old_conf > (conf or 0):
            return False

    rec = {"answer": answer, "source": source, "conf": conf,
           "stem": stem[:120]}
    if course_id:
        rec["courseId"] = str(course_id)
    if work_id:
        rec["workId"] = str(work_id)
    if course_name:
        rec["courseName"] = str(course_name)
    if work_title:
        rec["workTitle"] = str(work_title)
    if texts:
        rec["texts"] = list(texts)
    elif old and old.get("texts"):
        rec["texts"] = old["texts"]
    if old:
        for f in ("courseId", "workId", "courseName", "workTitle"):
            if not rec.get(f) and old.get(f):
                rec[f] = old[f]
    bank[k] = rec
    return save_bank(bank)


def bank_size():
    return len(load_bank())


def bank_groups():
    """把本地题库按作业分组，供 App 题库页展开查看。"""
    bank = load_bank()
    groups = {}
    for v in bank.values():
        cid = str(v.get("courseId") or "")
        wid = str(v.get("workId") or "")
        key = cid + "|" + wid
        g = groups.setdefault(key, {
            "courseId": cid, "workId": wid,
            "courseName": v.get("courseName") or "",
            "workTitle": v.get("workTitle") or "",
            "questions": [],
        })
        g["questions"].append({
            "stem": v.get("stem") or "",
            "answer": v.get("answer") or "",
            "texts": v.get("texts") or [],
            "source": v.get("source") or "",
        })
    out = []
    for g in groups.values():
        # 作业名称由 App/bridge 结合待办列表补全；这里不拼 workId。
        if not g["workTitle"] and not g["workId"]:
            g["workTitle"] = "历史题库（未分类）"
        g["count"] = len(g["questions"])
        out.append(g)
    out.sort(key=lambda x: (x["workTitle"], x["workId"]))
    return out


# ====================================================================
# 来自 cx_hw.py —— 作业读写
# ====================================================================

API_BASE = "https://mooc1-api.chaoxing.com/mooc-ans"
HDRS = {"X-Requested-With": "com.chaoxing.mobile",
        "Referer": "https://mooc1-api.chaoxing.com/"}

TYPE_MAP = {1: "单选题", 2: "多选题", 3: "判断题", 4: "填空题",
            5: "简答题", 6: "名词解释", 7: "论述题", 8: "计算题",
            9: "其他", 10: "连线题", 11: "排序题", 12: "阅读理解"}


def _strip(s):
    s = re.sub(r"<script.*?</script>|<style.*?</style>", "", s, flags=re.S)
    s = re.sub(r"<br\s*/?>", " ", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("&nbsp;", " ").replace("&amp;", "&")
    s = s.replace("&lt;", "<").replace("&gt;", ">").replace(chr(38) + "quot;", chr(34))
    return re.sub(r"\s+", " ", s).strip()


def get_answer_url(s, course_id, class_id, work_id, enc_task, user_id=""):
    """从 task-work 确认页里提取 doHomeWork 的完整 URL 参数"""
    url = API_BASE + "/work/phone/task-work"
    p = {"taskrefId": work_id, "courseId": course_id, "classId": class_id,
         "userId": user_id, "role": "", "source": "0", "vx": "0",
         "fromGroup": "0"}
    if enc_task:
        p["enc_task"] = enc_task
    r = s.get(url, params=p, headers=HDRS, allow_redirects=True, timeout=30)
    t = r.text
    if "无效的权限" in t:
        return None, "无效的权限（enc_task 失效或缺 cpi）"
    m = re.search(r"var url = location\.origin \+ _CP_ \+ '([^']+)'", t)
    if not m:
        m = re.search(r"/work/phone/doHomeWork\?[^'\"]+", t)
        if not m:
            return None, "确认页里没找到跳转 URL"
        return m.group(0), None
    q = m.group(1)
    return q.split("?", 1)[1] if "?" in q else "", None


def _mk_option(choice, label):
    """把页面原文清洗成干净的选项对象。

    页面 aria-label 里是 "A.社会主义" 这种带前缀的，
    有时还带「已选择」标记（当前已勾选的项）。
    下游（prompt 导出、AI 作答、文本匹配）都默认 text 是干净的，
    所以在源头就统一清洗，原文另外存在 raw_text。

    返回 {"choice": "A", "text": "社会主义", "raw_text": "A.社会主义已选择"}
    """
    raw = (label or "").strip()
    t = raw
    # 去掉「已选择」标记
    t = re.sub(r"已选择\s*$", "", t).strip()
    # 去掉开头的 "A." / "A、" / "A．" / "A:" 前缀（字母要和 choice 一致）
    t = re.sub(r"^[A-Za-z]\s*[.、．:：)）]\s*", "", t).strip()
    if not t:
        t = raw
    return {"choice": choice, "text": t, "raw_text": raw}


def parse_question(html):
    """从 doHomeWork 页面解析一道题"""
    ty = re.search(r'class=["\']titType["\'][^>]*>(.*?)</h2>', html, re.S)
    qtype = _strip(ty.group(1)) if ty else ""
    # 题干
    stem = ""
    m = re.search(r'<div class="ans-cc timuStyle[^"]*"[^>]*>', html)
    if m:
        stem = _strip(html[m.end():].split("<div")[0])
    if not stem:
        m = re.search(r'aria-label="题干"[^>]*>(.*?)</div>', html, re.S)
        if m:
            stem = _strip(m.group(1))
    # 题目 id
    aid = re.search(r'data="(?:answer)?(\d{6,})"', html)
    qid = aid.group(1) if aid else ""
    # 选项：单选用 class="choose"，多选用 class="dxcheck"
    # 单选: data="answer{id}" 多选: data="{id}"
    opts = []
    seen = set()
    pats = [
        # aria-label 在前，orichoice 在后
        (r'<span[^>]*data="(?:answer)?\d+"[^>]*aria-label="选项([^"]*)"[^>]*'
         r'orichoice="([^"]*)"', 1, 2),
        # orichoice 在前，aria-label 在后
        (r'<span[^>]*data="(?:answer)?\d+"[^>]*orichoice="([^"]*)"[^>]*'
         r'aria-label="选项([^"]*)"', 2, 1),
    ]
    for pat, li, ci in pats:
        for mm in re.finditer(pat, html, re.S):
            label = _strip(mm.group(li))
            choice = mm.group(ci).strip()
            if choice and choice not in seen:
                seen.add(choice)
                opts.append(_mk_option(choice, label))
    # 兜底：直接从 orichoice + 后面的 centerSpan 取
    if not opts:
        for mm in re.finditer(
                r'data="(?:answer)?\d+"[^>]*aria-label="选项([^"]*)"[^>]*'
                r'orichoice="([^"]*)"[^>]*>.*?</span>\s*<div[^>]*>([^<]*)</div>',
                html, re.S):
            label = _strip(mm.group(1)) or _strip(mm.group(3))
            choice = mm.group(2).strip()
            if choice and choice not in seen:
                seen.add(choice)
                opts.append(_mk_option(choice, label))
    opts.sort(key=lambda x: x["choice"])
    # 当前已选（回显）
    # 单选: name="answer{id}"；多选: name="answers{id}"（带 s）
    # 注意：value 可能出现在 name 前面，且未作答时 value="" —— 必须能拿到空值
    sel_val = ""
    # 优先从隐藏 input 的 value 取（这是唯一可信来源）
    for mm in re.finditer(r'<input\b[^>]*>', html):
        tag = mm.group(0)
        if not re.search(r'name="answers?%s"' % re.escape(qid), tag):
            continue
        vm = re.search(r'value="([^"]*)"', tag)
        if vm:
            sel_val = vm.group(1).strip()
        break
    # 只有 value 为空时，才回退去看「真正被勾选」的选项
    # 判据：选项容器 class 里带 check/cur/active，且**不能**用 orichoice 兜底
    # （orichoice 在每个选项上都有，拿它兜底会把「未作答」误判成「全选」）
    if not sel_val:
        picked = []
        for mm in re.finditer(
                r'class="([^"]*(?:choose|dxcheck)[^"]*)"[^>]*aria-label="选项([A-Z])',
                html):
            cls = mm.group(1)
            # 已选中的 class 是 "choose check checked" / "dxcheck check checked"
            # 未选中只有 "choose check" —— 所以必须要求出现 checked，
            # 单独出现 check 不代表选中（否则会把全部选项都算进来）
            if re.search(r'(?:^|\s)checked(?:\s|$)', cls):
                picked.append(mm.group(2))
        sel_val = ",".join(sorted(set(picked)))
    # 进度
    prog = re.search(r'<b aria-hidden="true">(\d+)/(\d+)</b>', html)
    total = int(prog.group(2)) if prog else None
    index = int(prog.group(1)) - 1 if prog else None
    # 多选判定：qtype 里有"多选"字样最可靠；否则看页面结构
    # 多选题的 input name 是 answers{qid}，单选是 answer{qid}
    # 注意：不能用 class="dxcheck" 判断 —— 页面里单选/多选模板可能同时存在
    if "多选" in qtype:
        is_multi = True
    elif qid:
        is_multi = bool(re.search(r'name="answers%s"' % re.escape(qid), html))
    else:
        is_multi = False
    # 主观题 / 填空题：答案录入框是 textarea name="answer{qid}{空序号}"
    blanks = sorted({int(x) for x in re.findall(
        r'<textarea[^>]*name="answer%s(\d+)"' % re.escape(qid), html)})
    # 空白数也可以从隐藏域 blankNum{qid}（形如 "1,"）读到
    m_bn = re.search(r'name="blankNum%s"[^>]*value="([^"]*)"' % re.escape(qid), html)
    if not blanks and m_bn:
        nums = [x for x in re.split(r"[,\s]+", m_bn.group(1)) if x.strip().isdigit()]
        blanks = list(range(1, len(nums) + 1))
    is_subjective = (not opts) and (
        bool(blanks) or any(k in qtype for k in ("简答", "论述", "名词", "材料", "分析"))
    )
    return {
        "qid": qid, "type": qtype, "stem": stem, "options": opts,
        "selected": sel_val,
        "index": index, "total": total, "multi": is_multi,
        "blanks": blanks, "subjective": is_subjective,
        "blankCount": len(blanks) or (1 if is_subjective else 0),
        "fields": get_form_fields(html),
    }


def _desktop_question_list(s, course_id, class_id, work_id):
    """从电脑版作业详情页按顺序取 [(qid, typeName)]。

    手机端 doHomeWork 对主观题只给当前题（翻页要 questionId），
    但电脑版页面把全部题目都渲染出来了，用它拿完整有序题号最稳。
    """
    try:
        d = work_detail(s, course_id, class_id, work_id,
                        get_cpi(s, course_id, class_id=class_id))
    except Exception:
        return []
    h = (d or {}).get("html") or ""
    blocks = list(re.finditer(r'<div[^>]*class="[^"]*questionLi[^"]*"[^>]*>', h))
    out = []
    seen = set()
    for idx, m in enumerate(blocks):
        end = blocks[idx + 1].start() if idx + 1 < len(blocks) else len(h)
        block = h[m.start():end]
        qm = re.search(r'id="question(\d+)"', m.group(0)) or re.search(r'id="question(\d+)"', block)
        tm = re.search(r'typeName="([^"]+)"', m.group(0)) or re.search(r'typeName="([^"]+)"', block)
        if not qm:
            continue
        qid = qm.group(1)
        if qid in seen:
            continue
        seen.add(qid)
        out.append((qid, tm.group(1) if tm else ""))
    return out


def parse_desktop_form(html):
    """解析电脑版答题页的 submitForm（整卷提交用）。

    返回 (action, fields, qids)；不是可作答页面时 action 为空。
    """
    m = re.search(r'<form[^>]*id="submitForm".*?</form>', html, re.S)
    if not m:
        return "", {}, []
    f = m.group(0)
    am = re.search(r'<form[^>]*action="([^"]*)"', f)
    action = am.group(1) if am else ""
    fields = {}
    for x in re.findall(r'<input[^>]*>', f):
        nm = re.search(r'name="([^"]*)"', x)
        vl = re.search(r'value="([^"]*)"', x)
        if nm and nm.group(1):
            fields[nm.group(1)] = html_lib.unescape(vl.group(1)) if vl else ""
    for name, val in re.findall(
            r'<textarea[^>]*name="([^"]+)"[^>]*>(.*?)</textarea>', f, re.S):
        fields[name] = html_lib.unescape(re.sub(r"<[^>]+>", "", val))
    qids = re.findall(r'<div[^>]*id="question(\d+)"', f)
    if not qids:
        qids = re.findall(r'id="question(\d+)"', f)
    return action, fields, qids


def save_paper_desktop(s, course_id, class_id, work_id, answers,
                       submit=False, timeout=60):
    """整卷一次性保存/提交（与网页端“暂时保存 / 提交”同一条路）。

    主观题的录入框有两种命名：answerEditor{qid}{空号}（简答）和
    answer{qid}（论述/材料题），这里按页面实际字段名填。
    """
    d = work_detail(s, course_id, class_id, work_id,
                    get_cpi(s, course_id, class_id=class_id))
    html = (d or {}).get("html") or ""
    action, fields, qids = parse_desktop_form(html)
    if not action:
        return {"status": False, "msg": "当前不是可作答页面（可能已交卷或未开放）"}
    fields = dict(fields)
    for qid in qids:
        val = answers.get(str(qid))
        if val is None:
            continue
        texts = list(val) if isinstance(val, (list, tuple)) else [str(val)]
        texts = [str(x) for x in texts]
        key1 = "answer%s" % qid
        key2 = "answerEditor%s1" % qid
        if key1 in fields:
            fields[key1] = texts[0]
        elif key2 in fields:
            fields[key2] = texts[0]
    fields["pyFlag"] = "" if submit else "1"
    fields["answerwqbid"] = ",".join(qids) + ","
    url = API_BASE + action + "&ua=pc&formType=post&saveStatus=1&version=1"
    if not submit:
        url += "&pyFlag=1"
    r = s.post(url, data=fields, headers=HDRS, timeout=timeout)
    try:
        return r.json()
    except Exception:
        return {"status": False, "msg": "非 JSON 响应: " + r.text[:200]}


def parse_desktop_questions(html):
    """从电脑版 doWork 页面解析全部题目（主观题的录入框也在里面）。

    返回 [{"qid","type","stem","blanks","fields"}]，
    fields 已合并全局字段与本题的 type/score/blankNum，可直接用于提交。
    """
    m = re.search(r'<form[^>]*id="submitForm".*?</form>', html, re.S)
    scope = m.group(0) if m else html
    fields = {}
    for x in re.findall(r'<input[^>]*>', scope):
        nm = re.search(r'name="([^"]*)"', x)
        vl = re.search(r'value="([^"]*)"', x)
        if not nm or not nm.group(1):
            continue
        name = nm.group(1)
        if re.match(r'^(?:type|score|blankNum)\d+$', name):
            continue
        fields[name] = vl.group(1) if vl else ""
    blocks = list(re.finditer(r'<div[^>]*class="[^"]*questionLi[^"]*"[^>]*>', scope))
    out = []
    seen = set()
    for idx, bm in enumerate(blocks):
        end = blocks[idx + 1].start() if idx + 1 < len(blocks) else len(scope)
        block = scope[bm.start():end]
        qm = re.search(r'id="question(\d+)"', bm.group(0)) or re.search(r'id="question(\d+)"', block)
        if not qm:
            continue
        qid = qm.group(1)
        if qid in seen:
            continue
        seen.add(qid)
        tm = re.search(r'typeName="([^"]+)"', bm.group(0)) or re.search(r'typeName="([^"]+)"', block)
        qtype = (tm.group(1) if tm else "").strip()
        if not qtype:
            # 批阅详情页有时没有 typeName，退回看题干前的 '(简答题)' 标记
            tm2 = re.search(r'class="[^"]*colorShallow[^"]*"[^>]*>\(([^)]+)\)', block)
            qtype = tm2.group(1).strip() if tm2 else ""
        stem = ""
        sm = re.search(r'<h3[^>]*class="[^"]*mark_name[^"]*"[^>]*>(.*?)</h3>', block, re.S)
        if sm:
            stem = _strip(sm.group(1))
            stem = re.sub(r'^\(?[^)]*题\)\s*', '', stem).strip()
            stem = re.sub(r'^\d+[.、．]\s*', '', stem).strip()
        if not stem:
            sm = re.search(r'<span[^>]*class="[^"]*qtContent[^"]*"[^>]*>(.*?)</span>', block, re.S)
            stem = _strip(sm.group(1)) if sm else ""
        blanks = sorted({int(x) for x in re.findall(
            r'name="answerEditor%s(\d+)"' % re.escape(qid), block)})
        if not blanks:
            blanks = sorted({int(x) for x in re.findall(
                r'name="answer%s(\d+)"' % re.escape(qid), block)})
        tk = re.search(r'name="tiankongsize%s"[^>]*value="([^"]*)"' % re.escape(qid), block)
        if not blanks and tk and tk.group(1).strip().isdigit():
            blanks = list(range(1, int(tk.group(1).strip()) + 1))
        f = dict(fields)
        at = re.search(r'name="answertype%s"[^>]*value="([^"]*)"' % re.escape(qid), block)
        if at:
            f["type%s" % qid] = at.group(1)
        if blanks:
            f["blankNum%s" % qid] = ",".join(str(i) for i in blanks) + ","
        for k in ("type%s" % qid, "score%s" % qid, "blankNum%s" % qid):
            hm = re.search(r'name="%s"[^>]*value="([^"]*)"' % re.escape(k), block)
            if hm:
                f[k] = hm.group(1)
        # 批阅页会带出「我的答案 / 正确答案」区块，主观题是整段文字
        m_mine = re.search(r'class="[^"]*stuAnswerContent[^"]*"[^>]*>(.*?)</(?:span|div)>',
                           block, re.S)
        mine_text = _strip(m_mine.group(1)) if m_mine else ""
        m_right = re.search(r'class="[^"]*rightAnswerContent[^"]*"[^>]*>(.*?)</(?:span|div)>',
                            block, re.S)
        right_text = _strip(m_right.group(1)) if m_right else ""
        # 未作答的主观题：平台把参考答案塞进了「我的答案」位置，并带「正确答案：」前缀。
        # 这种不能当成学生的交卷选择，否则前端会把参考答案显示成“交卷选择”。
        if mine_text.startswith("正确答案") or "正确答案：" in mine_text[:12]:
            ref = re.sub(r'^\s*正确答案[：:]\s*', '', mine_text).strip()
            if ref and not right_text:
                right_text = ref
            mine_text = ""
        mine_text = re.sub(r'^\s*我的答案[：:]\s*', '', mine_text).strip()
        out.append({
            "qid": qid, "type": qtype, "stem": stem, "blanks": blanks,
            "selected": "".join(re.findall(r"[A-Z]", mine_text)) or "",
            "selectedTexts": [mine_text] if mine_text else [],
            "correct": "".join(re.findall(r"[A-Z]", right_text)) or "",
            "correctText": right_text,
            "options": [], "selected": "", "index": idx, "total": len(blocks),
            "multi": False, "subjective": True,
            "blankCount": len(blanks) or 1, "fields": f,
        })
    return out


def fetch_all_by_ids(s, params, ids, timeout=30):
    """按 questionId 逐题读取（主观题翻页只能靠 questionId）。"""
    url = API_BASE + "/work/phone/doHomeWork"
    out = []
    for pos, qid in enumerate(ids):
        p = dict(params)
        p["index"] = str(pos)
        p["questionId"] = str(qid)
        try:
            r = s.get(url, params=p, headers=HDRS, timeout=timeout)
            q = parse_question(r.text)
        except Exception:
            continue
        if q.get("qid") and (q.get("options") or q.get("blanks")):
            out.append(q)
    return out, len(out), False


def fetch_all(s, params, max_n=None, sleep=0.0, workers=1):
    """遍历 index=0..N 抓全部题目；workers>1 时并行读取。"""
    url = API_BASE + "/work/phone/doHomeWork"

    def _fetch_one(i, sess):
        p = dict(params)
        p["index"] = str(i)
        r = sess.get(url, params=p, headers=HDRS, allow_redirects=True, timeout=30)
        return parse_question(r.text)

    def _ok(q):
        # 选择题看 options；主观题/填空题看 blanks
        return bool(q.get("qid")) and bool(q.get("options") or q.get("blanks"))

    first = _fetch_one(0, s)
    total = first.get("total")
    out = []
    if _ok(first):
        out.append(first)
    if max_n and len(out) >= max_n:
        return out, total, False
    if not total or total <= 1:
        i = 1
        bad_streak = 0
        while True:
            q = _fetch_one(i, s)
            if _ok(q):
                out.append(q)
                bad_streak = 0
            else:
                bad_streak += 1
                if bad_streak >= 3:
                    return out, total, True
            i += 1
            if max_n and len(out) >= max_n:
                break
            if i > 300:
                return out, total, True
        return out, total, False

    indexes = list(range(1, total))
    if max_n:
        indexes = indexes[:max(0, max_n - len(out))]
    if workers > 1 and len(indexes) > 1:
        from concurrent.futures import ThreadPoolExecutor

        def _worker(i):
            return i, _fetch_one(i, get_sess())

        results = {}
        with ThreadPoolExecutor(max_workers=max(1, min(int(workers), 4))) as pool:
            for i, q in pool.map(_worker, indexes):
                results[i] = q
        truncated = False
        for i in indexes:
            q = results.get(i) or {}
            if _ok(q):
                out.append(q)
            else:
                truncated = True
        return out, total, truncated

    bad_streak = 0
    for i in indexes:
        q = _fetch_one(i, s)
        if _ok(q):
            out.append(q)
            bad_streak = 0
        else:
            bad_streak += 1
            if bad_streak >= 3:
                return out, total, True
        if sleep:
            import time as _t
            _t.sleep(sleep)
    return out, total, False


def get_form_fields(html):
    """从 doHomeWork 页面提取提交表单需要的全部隐藏字段"""
    m = re.search(r'<form id="submitTest".*?</form>', html, re.S)
    block = m.group(0) if m else html
    f = {}
    for x in re.findall(r"<input[^>]*>", block):
        nm = re.search(r'name="([^"]*)"', x)
        vl = re.search(r'value="([^"]*)"', x)
        if nm and nm.group(1):
            f[nm.group(1)] = vl.group(1) if vl else ""
    return f


def build_form(page_fields, answers, multi_qids=None):
    """基于页面真实字段构造表单
    answers = {qid: 'B'}  或 {'qid': 'A,B'}
    multi_qids: 多选题的 qid 集合（这些题字段名是 answers{id}，带 s）
    """
    form = {}
    keep = ["courseId", "classId", "workRelationId", "workRelationAnswerId",
            "knowledgeid", "enc", "encWork", "source", "vx", "mooc",
            "workTimesEnc", "workExamUploadUrl", "workExamUploadCrcUrl",
            "questionId", "index", "tempSave"]
    for k in keep:
        if k in page_fields:
            form[k] = page_fields[k]
    form.setdefault("courseId", "")
    form.setdefault("knowledgeid", "0")
    # ⚠️ 关键：source 必须传 "1"，不能用页面隐藏域里的 "0"。
    # 实测：照抄页面 value="0" 提交 → {"msg":"无效的作答记录","status":false}
    #       改成 "1" → {"msg":"success！","answerId":...,"status":true}
    # 页面 JS 里 source 只是给别的接口用的，提交校验认的是 1。
    form["source"] = "1"
    form.setdefault("vx", "0")
    form.setdefault("tempSave", "true")
    multi_qids = set(str(x) for x in (multi_qids or []))
    for qid, val in answers.items():
        key = ("answers" if str(qid) in multi_qids else "answer") + str(qid)
        form[key] = val
        # type/score 直接沿用页面里的字段名（两种题都是 type{id}/score{id}）
        form["type" + str(qid)] = page_fields.get("type" + str(qid), "0")
        form["score" + str(qid)] = page_fields.get("score" + str(qid), "0")
    return form


def submit(s, form, temp_save=True, timeout=30):
    """temp_save=True 只保存；False 正式交卷"""
    url = API_BASE + "/work/phone/doNormalHomeWorkSubmit"
    f = dict(form)
    f["tempSave"] = "true" if temp_save else "false"
    r = s.post(url, params={"tempSave": "true" if temp_save else "false"},
               data=f, headers=HDRS, timeout=timeout)
    try:
        return r.json()
    except Exception:
        return {"status": False, "msg": "非 JSON 响应: " + r.text[:200]}


def _probe_answer_page(s, params, timeout=30):
    """答题页解析不到题目时，再探一次页面，提取平台提示语。

    ``fetch_all`` 遇到「已过时效 / 信息提示 / 作业已完成」这类页面时
    会返回 0 题（它只认 qid+options）；旧实现直接返回空列表，导致
    ``paper`` / ``prompt`` / ``apply`` 静默输出「题目数: 0」并 exit 0。
    这里把页面上的真实原因挖出来，交给上层报错。
    """
    try:
        p = dict(params)
        p["index"] = "0"
        r = s.get(API_BASE + "/work/phone/doHomeWork", params=p,
                  headers=HDRS, timeout=timeout)
        txt = re.sub(r"<script.*?</script>", "", r.text, flags=re.S)
        txt = re.sub(r"<[^>]+>", " ", txt)
        txt = re.sub(r"\s+", " ", txt).strip()
        if "已过时效" in txt:
            return ("平台提示「已过时效，不能操作!」——多半是这份作业已过截止时间，"
                    "或作答窗口未开放")
        if "作业已完成" in txt and "无法提交" in txt:
            return "平台提示「作业已完成，无法提交」——这份作业已交卷，要重做请先 redo"
        if "信息提示" in txt:
            return "平台返回「信息提示」页：%s" % txt[:120]
        if "无效的权限" in txt:
            return "平台返回「无效的权限」（enc_task 可能已过期）"
        return "答题页没有题目（页面文本：%s）" % (txt[:120] or "空页面")
    except Exception as e:
        return "答题页请求失败: %s" % str(e)[:80]


def load_review_questions(s, course_id, class_id, work_id, cpi=None):
    """从作业详情/批阅页解析历史题目（已过时效也能只读）。

    学习通 App 的「查看详情」实际就是这页，题量、选项、我的答案、
    正确答案都在；不能拿着它交卷，但可以重新查看题目。
    """
    if not cpi:
        cpi = get_cpi(s, course_id, class_id=class_id)
    if not cpi:
        return None, "拿不到 cpi，无法打开作业详情"
    d = work_detail(s, course_id, class_id, work_id, cpi)
    if d.get("error"):
        return None, "打开作业详情失败: %s" % str(d.get("error"))[:120]
    h = d.get("html") or ""
    matches = list(re.finditer(r'<div[^>]*class="[^"]*\bquestionLi\b[^"]*"[^>]*>', h))
    if not matches:
        return None, "作业详情页没有解析出题目"

    def plain(x):
        x = re.sub(r"<br\s*/?>", " ", x, flags=re.S)
        x = re.sub(r"<[^>]+>", " ", x)
        x = html_lib.unescape(x)
        return re.sub(r"\s+", " ", x).strip()

    qs = []
    for idx, m in enumerate(matches):
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(h)
        block = h[m.start():end]
        tag = m.group(0)
        qm = re.search(r'id="question(\d+)"', tag) or re.search(r'data="(\d+)"', tag)
        if not qm:
            continue
        qid = qm.group(1)
        typ_m = re.search(r'class="[^"]*colorShallow[^"]*"[^>]*>\s*\(([^)]+)\)', block)
        typ = (typ_m.group(1) if typ_m else "").strip()
        # 题干可能带嵌套 <p><span>，不能只截到第一个 </span>；整段 h3 读取。
        stem_m = re.search(r'<h3[^>]*class="[^"]*mark_name[^"]*"[^>]*>(.*?)</h3>', block, re.S)
        if not stem_m:
            stem_m = re.search(r'<span[^>]*class="[^"]*qtContent[^"]*"[^>]*>(.*?)</span>', block, re.S)
        stem = plain(stem_m.group(1)) if stem_m else ""
        # 去掉 "15. (单选题)" 前缀，只保留题干
        stem = re.sub(r'^\s*\d+[.、．]\s*\([^)]*\)\s*', '', stem).strip()
        options = []
        opts_m = re.search(r'<ul[^>]*class="[^"]*qtDetail[^"]*"[^>]*>(.*?)</ul>', block, re.S)
        if opts_m:
            for li in re.findall(r'<li[^>]*>(.*?)</li>', opts_m.group(1), re.S):
                raw = plain(li)
                om = re.match(r'^([A-Za-z])\s*[.、．:：)）]\s*(.*)$', raw)
                if om:
                    options.append(_mk_option(om.group(1).upper(), om.group(2).strip()))
        if not stem or not options:
            continue
        mine_m = re.search(r'class="[^"]*stuAnswerContent[^"]*"[^>]*>(.*?)</span>', block, re.S)
        mine = "".join(re.findall(r"[A-Z]", plain(mine_m.group(1)) if mine_m else ""))
        right_m = re.search(r'class="[^"]*rightAnswerContent[^"]*"[^>]*>(.*?)</span>', block, re.S)
        right = "".join(re.findall(r"[A-Z]", plain(right_m.group(1)) if right_m else ""))
        qs.append({
            "qid": qid,
            "type": "%d. %s" % (idx + 1, typ or "题目"),
            "stem": stem,
            "options": options,
            "selected": mine,
            "index": idx,
            "total": len(matches),
            "multi": ("多选" in typ) or len(right) > 1,
            "fields": {},
            "review_only": True,
            "correct": right,
        })
    if not qs:
        return None, "作业详情页没有解析出完整题目"
    return qs, None


def _refresh_enc_task(s, work_id, current=""):
    """从最新待办里取当前作业的 enc_task，重做后旧值会失效。"""
    try:
        for it in fetch_all_pending(s) or []:
            if str(it.get("workId") or "") == str(work_id):
                fresh = str(it.get("enc_task") or "")
                if fresh:
                    return fresh
    except Exception:
        pass
    return current


def load_paper(s, course_id, class_id, work_id, enc_task, user_id="", max_n=None,
               workers=1):
    """一站式：拿参数 → 遍历题目。返回 (params, questions, err)"""
    qs, err = get_answer_url(s, course_id, class_id, work_id, enc_task, user_id)
    if err:
        # 重做后 enc_task 会变；旧上下文可能被平台判成“不允许重做”，
        # 只有失败时才刷新一次待办，避免正常读题多一次请求。
        fresh = _refresh_enc_task(s, work_id, enc_task)
        if fresh and fresh != enc_task:
            qs2, err2 = get_answer_url(
                s, course_id, class_id, work_id, fresh, user_id)
            if not err2:
                qs, err = qs2, None
                enc_task = fresh
    if err:
        # 已过时效/已交卷时作答页打不开，但详情页仍保留完整题目，只读回退。
        review_qs, _re = load_review_questions(s, course_id, class_id, work_id)
        if review_qs:
            return {"courseId": str(course_id), "classId": str(class_id),
                    "workId": str(work_id)}, review_qs, None
        return None, None, err
    q = {}
    for kv in qs.split("&"):
        if "=" in kv:
            k, v = kv.split("=", 1)
            q[k] = v
    need = ["courseId", "classId", "workId", "workAnswerId", "enc"]
    if not all(k in q for k in need):
        # 缺 workAnswerId 有两种可能：
        #   1) 作业没开过 —— 平台会拒绝，提示「已过时效，不能操作!」
        #   2) 作业已过截止时间 —— 只能看详情（preview），不能作答
        # 直接去探一次，把原因说清楚，而不是甩一串参数给用户。
        probe = dict(q)
        probe["index"] = "0"
        reason = ""
        try:
            r = s.get(API_BASE + "/work/phone/doHomeWork", params=probe,
                      headers=HDRS, timeout=30)
            txt = re.sub(r"<script.*?</script>", "", r.text, flags=re.S)
            txt = re.sub(r"<[^>]+>", " ", txt)
            txt = re.sub(r"\s+", " ", txt).strip()
            if "已过时效" in txt:
                reason = ("平台提示「已过时效，不能操作!」——"
                          "多半是这份作业已过截止时间，或作答窗口未开放")
            elif "信息提示" in txt:
                reason = "平台返回「信息提示」页：%s" % txt[:120]
        except Exception:
            pass
        if not reason:
            reason = "确认页没有给出 workAnswerId（作业可能从未开始作答）"
        return None, None, ("无法进入答题页：%s\n"
                            "   该作业当前只能查看详情，不能作答。"
                            "请确认是否已过截止时间。" % reason)
    params = dict(q)
    # 主观题（简答/论述）用电脑版题号列表逐题读取，手机端口令翻页只认 questionId
    try:
        _dq = _desktop_question_list(s, course_id, class_id, work_id)
    except Exception:
        _dq = []
    _subjective_hw = any(
        any(k in (t or "") for k in ("简答", "论述", "名词", "材料", "分析"))
        for _qid, t in _dq
    )
    if _subjective_hw and len(_dq) >= 2:
        try:
            _detail = work_detail(s, course_id, class_id, work_id,
                                  get_cpi(s, course_id, class_id=class_id))
            _desktop_qs = parse_desktop_questions((_detail or {}).get("html") or "")
        except Exception:
            _desktop_qs = []
        if _desktop_qs:
            # 手机端提交要的全局字段（enc / workRelationAnswerId 等）从首页取一次
            try:
                _p0 = dict(params)
                _p0["index"] = "0"
                _r0 = s.get(API_BASE + "/work/phone/doHomeWork", params=_p0,
                           headers=HDRS, timeout=30)
                _base = get_form_fields(_r0.text)
            except Exception:
                _base = {}
            for _q in _desktop_qs:
                _own = dict(_q.get("fields") or {})
                _f = dict(_own)
                # 手机端页面字段（enc / workRelationAnswerId 等）优先，避免用电脑版表单里的旧值
                _f.update(_base)
                for _k in list(_own):
                    if _k.startswith(("type", "blankNum")) and _k.endswith(str(_q.get("qid"))):
                        _f[_k] = _own[_k]
                _q["fields"] = _f
            return params, _desktop_qs, None
        answers, total, truncated = fetch_all_by_ids(
            s, params, [x[0] for x in _dq])
        if answers:
            return params, answers, None
    params["courseId"] = q["courseId"]
    params["classId"] = q["classId"]
    params["workId"] = q["workId"]
    params["workAnswerId"] = q["workAnswerId"]
    params["enc"] = q["enc"]
    params.setdefault("knowledgeid", "0")
    params.setdefault("mooc", "1")
    params["source"] = "0"
    # 保留 get_answer_url 里的 checkIntegrity / cpi / msgId 等，
    # 少了 checkIntegrity 时平台会返回「无效的作答记录」。
    answers, total, truncated = fetch_all(s, params, max_n=max_n, workers=workers)
    if not answers:
        fresh = _refresh_enc_task(s, work_id, enc_task)
        if fresh and fresh != enc_task:
            qs2, err2 = get_answer_url(
                s, course_id, class_id, work_id, fresh, user_id)
            if not err2:
                q = {}
                for kv in qs2.split("&"):
                    if "=" in kv:
                        k, v = kv.split("=", 1)
                        q[k] = v
                if all(k in q for k in need):
                    params = dict(q)
                    params["courseId"] = q["courseId"]
                    params["classId"] = q["classId"]
                    params["workId"] = q["workId"]
                    params["workAnswerId"] = q["workAnswerId"]
                    params["enc"] = q["enc"]
                    params.setdefault("knowledgeid", "0")
                    params.setdefault("mooc", "1")
                    params["source"] = "0"
                    answers, total, truncated = fetch_all(
                        s, params, max_n=max_n, workers=workers)
    if not answers:
        # 不能静默返回 0 题：多半是「已过时效 / 作业已完成 / 信息提示」页。
        # 先尝试详情页只读回退（App「查看详情」同源页面）。
        review_qs, _re = load_review_questions(s, course_id, class_id, work_id)
        if review_qs:
            return params, review_qs, None
        reason = _probe_answer_page(s, params)
        return None, None, ("无法进入答题页：%s\n"
                            "   该作业当前只能查看详情，不能作答。"
                            "请确认是否已过截止时间。" % reason)
    # ★ 题单覆盖校验：页面进度条给的 total 必须等于实际解析出的题数。
    # 否则说明卷面里混有当前版本不支持的题型（填空/主观题等），
    # 继续往下会生成残缺计划、保存残缺答案，甚至交残缺卷 —— 必须 fail closed。
    if total is not None and len(answers) < total:
        return None, None, (
            "答题页解析不完整：页面共 %d 题，只解析出 %d 题。\n"
            "   可能包含当前版本不支持的题型（填空题 / 主观题等），"
            "或页面结构已变化。\n"
            "   已中止，避免生成残缺计划或交残缺卷。请先用 paper/prompt 核对题数。"
            % (total, len(answers)))
    if truncated and total is None:
        return None, None, (
            "答题页解析不完整：连续多页都没有解析出题目，已中止。\n"
            "   可能包含当前版本不支持的题型（填空题 / 主观题等），"
            "或页面结构已变化。")
    # 已交卷时 work_detail.url 会变成 mooc2/work/view；但活动答题页有时仍能打开。
    # 为保证 paper/prompt 也返回只读批阅数据，这里统一按详情页 URL 强制回退。
    try:
        cpi = get_cpi(s, course_id, class_id=class_id)
        if cpi:
            wd = work_detail(s, course_id, class_id, work_id, cpi) or {}
            if "/mooc2/work/view" in str(wd.get("url") or ""):
                rq, _re = load_review_questions(s, course_id, class_id, work_id, cpi)
                if rq:
                    return params, rq, None
    except Exception:
        pass
    return params, answers, None

def read_paper_for_app(s, course_id, class_id, work_id, enc_task="", user_id="",
                       workers=4):
    """App 读题入口：刷新上下文、识别只读/可作答、并行读题。

    返回 dict:
      params/questions/err/reviewOnly/activeHint/title/courseName
    """
    pending = []
    try:
        pending = fetch_all_pending(s) or []
    except Exception:
        pass
    fresh_enc = ""
    title = ""
    course_name = ""
    for it in pending:
        if str(it.get("workId") or "") == str(work_id):
            fresh_enc = str(it.get("enc_task") or "")
            title = it.get("title") or ""
            course_name = it.get("courseName") or ""
            break
    if fresh_enc:
        enc_task = fresh_enc

    cpi = None
    wd_url = ""
    try:
        cpi = get_cpi(s, str(course_id), class_id=str(class_id))
        if cpi:
            wd = work_detail(s, str(course_id), str(class_id), str(work_id),
                             str(cpi)) or {}
            wd_url = str(wd.get("url") or "")
    except Exception:
        pass

    # 已交卷：直接读批阅页，避免先读活动页。
    if "/mooc2/work/view" in wd_url:
        rqs, rerr = load_review_questions(
            s, str(course_id), str(class_id), str(work_id), str(cpi))
        if not rerr and rqs:
            return {"params": {}, "questions": rqs, "err": None,
                    "reviewOnly": True, "activeHint": False,
                    "title": title, "courseName": course_name}
        # 主观题批阅页没有选项，load_review_questions 解不出来；
        # 退回按详情页解析（只读展示题干与已存答案）。
        try:
            _d = work_detail(s, str(course_id), str(class_id), str(work_id),
                             str(cpi)) or {}
            _qs = parse_desktop_questions(_d.get("html") or "")
            if _qs:
                for _q in _qs:
                    _q["review_only"] = True
                    _q["subjective"] = True
                    _q["blankCount"] = len(_q.get("blanks") or []) or 1
                return {"params": {}, "questions": _qs, "err": None,
                        "reviewOnly": True, "activeHint": False,
                        "title": title, "courseName": course_name}
        except Exception:
            pass

    active_hint = "/mooc2/work/dowork" in wd_url
    if active_hint:
        # 平台已允许重做：旧 enc_task 一定不能再用。
        enc_task = ""
    params, qs, err = load_paper(
        s, str(course_id), str(class_id), str(work_id), enc_task,
        user_id=user_id, workers=workers)
    if active_hint and qs and any(q.get("review_only") for q in qs):
        for retry_enc in ("", fresh_enc):
            p2, q2, e2 = load_paper(
                s, str(course_id), str(class_id), str(work_id), retry_enc,
                user_id=user_id, workers=workers)
            if not e2 and q2 and not any(q.get("review_only") for q in q2):
                params, qs, err = p2, q2, None
                break
    review_only = bool(qs and any(
        q.get("review_only") or q.get("correct") for q in qs))
    return {"params": params or {}, "questions": qs or [], "err": err,
            "reviewOnly": review_only, "activeHint": active_hint and not review_only,
            "title": title, "courseName": course_name}


def _latest_times(s, course_id, class_id, work_id, work_answer_id="", timeout=25):
    """取批阅页需要的 times（= 作业详情页 recordsJson 里的 activeIndex）。

    这是唯一可靠的来源：
      - mtaskmsgspecial 页面没有 id="times"，作业完成后还会 403
      - 硬编码 26 在重做后必然错位，会读到上一份旧答卷
    取不到时返回 1（最保守，至少不会读到别的记录）。
    """
    cpi = get_cpi(s, course_id, timeout=timeout, class_id=class_id)
    if not cpi:
        return 1
    d = work_detail(s, course_id, class_id, work_id, cpi, timeout=timeout)
    t = d.get("html") or ""
    m = re.search(r'"activeIndex"\s*:\s*(\d+)', t)
    if m:
        return int(m.group(1))
    # 退路：redoTimes 表达式里的第三个数字就是已用次数
    m = re.search(r'redoTimes\s*=\s*\d+\s*\+\s*(\d+)\s*-\s*(\d+)', t)
    if m:
        try:
            return int(m.group(1))
        except Exception:
            pass
    return 1


def _count_questions(html):
    """统计批阅页里"应该有多少题"，用于校验题号是否可能错位。

    页面没有显式题号，但每题都有 rightAnswerContent（正确答案块）。
    它和"教师批阅"块理论上一一对应；若数量不同，说明有题目缺批阅块，
    顺序推出来的题号就会错位。
    """
    right = html.count('rightAnswerContent')
    teacher = html.count('grayDiv">教师批阅')
    # 两者一致时就是真实题数；不一致时以较大值为准（保守）
    return max(right, teacher)


def std_answers(s, course_id, class_id, work_id, work_answer_id,
                times=None, is_accessibility=0, timeout=40,
                enc_task="", user_id=""):
    """拿到批阅页上的标准答案。
    返回 {全局题号: {'letters': ['A','B'], 'texts': ['共产主义'],
                     'mine': ['C'], 'sections': [...]}}
    需要作业已提交（页面会显示「教师批阅」块）。
    """
    url = API_BASE + "/work/phone/selectWorkQuestionYiPiYue"
    # times 不传时，从作业详情页的 recordsJson 里取「当前记录索引 activeIndex」。
    # 早期实现走 mtaskmsgspecial + 硬编码 26，作业重做后就会读到旧记录，
    # 表现为「我的答案全空」。
    if times is None:
        times = _latest_times(s, course_id, class_id, work_id,
                              work_answer_id, timeout=timeout)
    p = {
        "courseId": course_id, "classId": class_id,
        "workAnswerId": work_answer_id, "workId": work_id,
        "mooc": "", "ut": "s", "isReport": "false",
        "times": str(times), "isAccessibility": str(is_accessibility),
        "index": "1",
    }
    r = s.get(url, params=p, headers=HDRS, timeout=timeout, allow_redirects=True)
    html = r.text
    if "教师批阅" not in html:
        return None, html

    # 逐题标准答案。注意：不解析答题卡的 aria-label="对/错"，
    # 那份对错是按区块独立编号的，和全局题号对不上（曾经因此错判 14 对 11 错）。
    # 这里直接用「正确字母 vs 我的字母」比对，更可靠。
    parts = html.split('<div class="grayDiv">教师批阅</div>')[1:]
    out = {}
    for idx, seg in enumerate(parts, start=1):
        m = re.search(
            r'rightAnswerContent"\s*>([^<]*)</span>\s*，\s*'
            r'<span class="element-invisible-hidden">([^<]*)</span>', seg)
        # 注意：真实 HTML 里是 <span class="stuAnswerContent" >BC</span>
        # 引号与 > 之间有空格，早期正则写成 stuAnswerContent"> 会完全匹配不到，
        # 导致「我的答案」全空、std 误报「多选题全错」。
        mine = re.search(r'stuAnswerContent"\s*>([^<]*)</span>', seg)
        letters = []
        texts = []
        if m:
            letters = [c for c in re.sub(r'[^A-Z]', '', m.group(1))]
            raw = m.group(2).strip().strip(',，;').strip()
            texts = [x.strip() for x in raw.split(';') if x.strip()]
        else:
            m2 = re.search(r'rightAnswerContent"\s*>([^<]*)</span>', seg)
            if m2:
                letters = [c for c in re.sub(r'[^A-Z]', '', m2.group(1))]
        mine_l = []
        if mine:
            mine_l = [c for c in re.sub(r'[^A-Z]', '', mine.group(1))]
        out[idx] = {'letters': letters, 'texts': texts, 'mine': mine_l}

    # 题号是按「批阅块出现顺序」推出来的，页面里没有显式题号。
    # 若某题缺批阅块，后面的题号会整体前移 —— 所以做一次数量校验：
    # 页面题干数（Zy_TItle / qtDetail 之类的题目标记）应等于批阅块数。
    # 数量对不上时，只在返回值里挂个警告，让上层决定要不要用。
    warn = None
    try:
        expect = _count_questions(html)
        if expect and expect != len(parts):
            warn = ("批阅块数(%d) 与题目数(%d) 不一致，题号可能错位，请人工核对"
                    % (len(parts), expect))
    except Exception:
        pass

    # 对错：优先用「正确字母 vs 我的答案」比对（答题卡页的对错与本页题号不通用）
    for k, v in out.items():
        if v['letters']:
            v['ok'] = (sorted(v['letters']) == sorted(v['mine']))
        else:
            v['ok'] = None
    return out, html, warn



def review_score(s, course_id, class_id, work_id, work_answer_id,
                 times=None, timeout=40):
    """从批阅页累加每题得分，得到这份作业的实际分数。

    为什么要单独算：作业列表接口（work/stu-work）根本不返回分数，
    详情页（mooc2/work/view）里也没有成绩区块。
    唯一有分数的地方是批阅页：每题写着「得 4 分」。

    返回 (score, detail)：
      score  —— float 或 None（没批阅/拿不到）
      detail —— {'got': 累加值, 'n': 题数, 'per': [每题得分]}
    """
    url = API_BASE + "/work/phone/selectWorkQuestionYiPiYue"
    if times is None:
        try:
            times = _latest_times(s, course_id, class_id, work_id,
                                  work_answer_id, timeout=timeout)
        except Exception:
            times = 0
    p = {
        "courseId": course_id, "classId": class_id,
        "workAnswerId": work_answer_id, "workId": work_id,
        "mooc": "", "ut": "s", "isReport": "false",
        "times": str(times), "isAccessibility": "0", "index": "1",
    }
    try:
        r = s.get(url, params=p, headers=HDRS, timeout=timeout,
                  allow_redirects=True)
    except Exception:
        return None, None
    h = r.text or ""
    if "教师批阅" not in h:
        return None, None
    # 每题得分：，得<span class="font40"> 4 </span>分
    per = [float(x) for x in re.findall(
        r'得\s*<span class="font40">\s*([0-9.]+)\s*</span>\s*分', h)]
    if not per:
        return None, None
    total = round(sum(per), 2)
    if total == int(total):
        total = int(total)
    return total, {"got": total, "n": len(per), "per": per}


def work_detail(s, course_id, class_id, work_id, cpi, timeout=25):
    """作业详情页：分数 / 剩余重做次数 / 是否有重做按钮 / 重做跳转 URL。

    走 stucoursemiddle，由服务端 302 到 mooc2/work/view。
    这个入口比 mtaskmsgspecial 稳，已提交和未提交状态都能进。
    返回 dict：{url, score, redo_left, can_redo, has_look, view_url, html}
    """
    url = API_BASE.replace("/mooc-ans", "") + "/visit/stucoursemiddle"
    p = {
        "courseid": course_id, "clazzid": class_id, "cpi": cpi,
        "ismooc2": "1", "pageHeader": "8",
        "skipFaceTimeStamp": "0", "skipFaceEnc": "null",
        "taskrefId": work_id, "workOrExam": "work",
    }
    try:
        r = s.get(url, params=p, headers=HDRS, timeout=timeout, allow_redirects=True)
    except Exception as e:
        return {"error": str(e)[:80]}
    t = r.text
    out = {"url": r.url, "html": t, "error": None}

    # 只在“确实没有作业内容”时才认定是 3004 错误页：
    # 单看 "3004" 会误伤 —— 题目哈希里随便一段数字都可能命中（如 bf3576765 3004 172a…）。
    if "无效的权限" in t or "页面已失效" in t or (
        "questionLi" not in t
        and re.search(r'(?:"errCode"|\'errCode\'|errCode)\s*[:=]\s*"?3004', t)
    ):
        out["error"] = "无效的权限 / 页面已失效（3004）"

    # 分数：最终成绩<span><i class="custom-style">100</i>分</span>
    m = re.search(r'Finalresult[^>]*>\s*最终成绩\s*<span>\s*<i[^>]*>\s*([0-9.]+)\s*</i>', t)
    if not m:
        m = re.search(r'class="achievement"[^>]*>\s*本次成绩\s*<i[^>]*>\s*([0-9.]+)', t)
    if not m:
        m = re.search(r'最终成绩[\s\S]{0,120}?<i[^>]*>\s*([0-9.]+)\s*</i>\s*分', t)
    if not m:
        # 新版/不同模板兜底：最终成绩附近 200 字符内的第一个数字。
        m = re.search(r'最终成绩[\s\S]{0,200}?<i[^>]*>\s*([0-9]{1,3}(?:\.[0-9]+)?)', t)
    if not m:
        m = re.search(r'本次成绩[\s\S]{0,200}?<i[^>]*>\s*([0-9]{1,3}(?:\.[0-9]+)?)', t)
    if not m:
        m = re.search(r'最终成绩[\s\S]{0,200}?>\s*([0-9]{1,3}(?:\.[0-9]+)?)\s*<', t)
    if not m:
        # 作业详情页（无最终成绩头部）用 resultNum 展示总分。
        m = re.search(
            r'class="resultNum"[^>]*>\s*<i[^>]*>\s*([0-9]{1,3}(?:\.[0-9]+)?)\s*</i>',
            t,
        )
    out["score"] = m.group(1) if m else None

    # 剩余重做次数：var redoTimes = 10 + 51 - 51;
    m = re.search(r'redoTimes\s*=\s*([0-9\s+\-]+);', t)
    left = None
    if m:
        try:
            left = eval(m.group(1).strip())
        except Exception:
            left = None
    out["redo_left"] = left

    out["can_redo"] = "redoWork(" in t or 'class="redo"' in t
    out["has_look"] = "查看详情" in t

    # 重做后跳转的 dowork URL（里面带 standardEnc）
    m = re.search(r'location\.href\s*=\s*"(/mooc-ans/mooc2/work/dowork\?[^"]+)"', t)
    out["view_url"] = m.group(1) if m else None
    return out


def get_cpi(s, course_id, timeout=25, class_id=""):
    """取该课程/班级对应的 cpi。

    重要：backclazzdata 里 channelList[].key **是 classId，不是 courseId**
    （实测：key 就是 classId，courseid 字段是 None）。
    所以能用 classId 匹配就优先用 classId —— 只有一门课时靠「退路」
    碰巧能中的老逻辑，在 7 门课账号上会直接返回 None。
    """
    try:
        r = s.get("https://mooc1-api.chaoxing.com/mycourse/backclazzdata?view=json&rss=1",
                  headers=HDRS, timeout=timeout, allow_redirects=False)
        data = r.json()
    except Exception:
        return None
    chans = [c for c in (data.get("channelList") or []) if c.get("cpi")]
    # 1) classId 精确匹配（最可靠）
    if class_id:
        for c in chans:
            if str(c.get("key")) == str(class_id):
                return str(c["cpi"])
    # 2) courseId 匹配（兼容部分返回 courseid 的情况）
    for c in chans:
        if str(c.get("key")) == str(course_id) or \
                str(c.get("courseid")) == str(course_id):
            return str(c["cpi"])
    # 3) 只有一门课时的退路
    if len(chans) == 1:
        return str(chans[0]["cpi"])
    return None


def redo(s, course_id, class_id, work_id, work_answer_id, cpi="", timeout=30):
    """申请重做。

    **必须带 cpi**，否则服务端一律返回 {"msg":"重做失败","status":0}。
    cpi 可用 get_cpi() 从 backclazzdata 取，或用 cx.py list 显示的班级 cpi。
    返回 (是否成功, 原始 json)
    """
    url = API_BASE + "/work/phone/redo"
    p = {"workId": work_id, "classId": class_id,
         "courseId": course_id, "workAnswerId": work_answer_id}
    if cpi:
        p["cpi"] = cpi
    r = s.get(url, params=p, headers=HDRS, timeout=timeout)
    try:
        data = r.json()
    except Exception:
        return False, {"raw": r.text[:300]}
    return (data.get("status") == 1), data


# ====================================================================
# 来自 cx_solve.py —— 作答引擎
# ====================================================================

sys.path.insert(0, HERE)

def _norm_text(s):
    """选项文本归一化，去掉 A. B. 这类前缀和标点"""
    s = s or ""
    s = re.sub(r"^[A-Za-z][.、．]\s*", "", s.strip())
    s = re.sub(r"[\s\u3000]+", "", s)
    s = re.sub(r"[，。、；：？！,.;:?!\"'“”‘’《》<>【】\[\]()（）]", "", s)
    return s.lower()


def match_option_solve(answer_text, options):
    """把「答案文本」匹配到本题选项的字母上
    answer_text 可能是 "共产主义" 或 "B.共产主义" 或 "A,B,C" 或 "A、B"
    返回 (letters_list, matched_bool)
    """
    if not answer_text:
        return [], False
    options = options or []
    if not options:
        return [], False

    # 情况1：纯字母（A / AB / A,B / A、B）
    letters_only = re.sub(r"[^A-Za-z]", "", answer_text)
    cleaned = re.sub(r"[,，、;；\s]+", "", answer_text)
    if letters_only and len(letters_only) <= len(options) and \
            letters_only.upper() == cleaned.upper():
        valid = set(o["choice"].upper() for o in options)
        ls = [c.upper() for c in letters_only]
        if all(x in valid for x in ls):
            return ls, True

    # 情况2：文本匹配
    # 优先用 ; / ； / 换行 分隔多个选项文本（AGENTS 约定的格式）。
    # 不能一上来就按 ，、 切分：选项文本本身可能含这些标点，
    # 例如「马克思主义是不断发展的开放理论，始终站在时代前沿」。
    base = re.sub(r"^[A-Za-z][.、．]", "", answer_text).strip()
    parts = [p.strip() for p in re.split(r"[;；\n]+", base) if _norm_text(p.strip())]
    if not parts:
        parts = [answer_text]

    hits = []
    for p in parts:
        np = _norm_text(p)
        if not np:
            continue
        # 1) 完全相等优先
        exact = [o for o in options if _norm_text(o["text"]) == np]
        if exact:
            hits.append(exact[0]["choice"])
            continue
        # 2) 互为子串：取长度最接近的，并列则放弃（避免
        #    「社会主义」vs「中国特色社会主义」这类歧义错配）
        cands = []
        for o in options:
            no = _norm_text(o["text"])
            if not no:
                continue
            if np in no or no in np:
                cands.append((abs(len(no) - len(np)), o["choice"]))
        if cands:
            cands.sort()
            if len(cands) == 1 or cands[1][0] > cands[0][0]:
                hits.append(cands[0][1])
            continue
        # 3) 字符重叠率兜底（阈值提高，宁可不解出也不猜错）
        best, best_score = None, 0
        tie = False
        for o in options:
            no = _norm_text(o["text"])
            if not no:
                continue
            common = len(set(np) & set(no))
            score = int(common * 100 / max(len(set(np)), 1)) if common else 0
            if score > best_score:
                best, best_score, tie = o["choice"], score, False
            elif score == best_score and score > 0:
                tie = True
        if best and not tie and best_score >= 80:
            hits.append(best)

    if not hits and len(parts) == 1 and re.search(r"[,，、]", base):
        # 兼容旧格式：用逗号/顿号分隔多个答案文本（逐个精确匹配）
        alt = [p for p in re.split(r"[,，、]+", base) if _norm_text(p)]
        if len(alt) > 1:
            for p in alt:
                np = _norm_text(p)
                exact = [o for o in options if _norm_text(o["text"]) == np]
                if exact:
                    hits.append(exact[0]["choice"])

    hits = sorted(set(hits))
    return hits, bool(hits)


def pick_wrong(question, correct_letters, rng):
    """把正确答案改成一个错的（用于控分）。

    单选：换成一个别的字母
    多选：去掉一个（少选即 0 分）
    返回新的字母列表；若**无法构造错误答案**则返回 None，
    调用方据此跳过这题、不要标记 is_wrong（否则统计会说错其实没错）。
    """
    opts = [o["choice"] for o in question["options"]]
    if len(opts) < 2:
        return None
    if question["multi"]:
        cur = list(correct_letters)
        if len(cur) > 1:
            cur.pop(rng.randrange(len(cur)))
            return cur
        others = [x for x in opts if x not in cur]
        return [rng.choice(others)] if others else None
    others = [x for x in opts if x not in correct_letters]
    return [rng.choice(others)] if others else None


def _closest_subset(scores, gap, max_n=None):
    """从 scores 里挑一组，使其和尽量接近 gap，返回下标列表。

    用「按分值累加可达和」的 DP，避免贪心在不等分试卷上偏太多
    （例如 3 分单选 + 6 分多选，想扣 5 分时贪心会扣掉 6 分）。

    分值先转成整数分（×100）再算，避免浮点误差。
    """
    if not scores or gap <= 0:
        return []

    unit = []
    for s in scores:
        try:
            v = float(s)
        except (TypeError, ValueError):
            v = 0.0
        unit.append(max(0, int(round(v * 100))))
    target = int(round(float(gap) * 100))
    if target <= 0:
        return []

    limit = max_n if max_n else len(scores)

    # dp[v] = 达到和 v 时用的题数最少的那个组合（存下标列表）
    dp = {0: []}
    for idx, w in enumerate(unit):
        if w <= 0:
            continue
        # 逆序更新，避免同一题用两次
        for v in sorted(dp.keys(), reverse=True):
            nv = v + w
            if nv > target + max(unit):  # 略微超出也保留，用于比较接近程度
                continue
            prev = dp[v]
            if len(prev) >= limit:
                continue
            cand = prev + [idx]
            if nv not in dp or len(dp[nv]) > len(cand):
                dp[nv] = cand

    # 取「和的偏差最小」；偏差相同时取题数少的
    best_v, best_combo = 0, []
    for v, combo in dp.items():
        if not combo:
            continue
        cur_gap = abs(v - target)
        best_gap = abs(best_v - target)
        if cur_gap < best_gap or (cur_gap == best_gap and len(combo) < len(best_combo)):
            best_v, best_combo = v, combo
    return sorted(best_combo)


def _item_score(it, questions):
    """取某道题的真实分值。优先用 page_fields 里的 score{qid}，
    取不到就退化为 0（此时控分会变成按题数错）。"""
    try:
        q = questions[it["index"]]
    except Exception:
        return 0.0
    f = q.get("fields") or {}
    raw = f.get("score" + str(q.get("qid", "")))
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 0.0


def plan(questions, resolve_fn, target_score=None, wrong_ratio=None,
         seed=None, total_score=None):
    """生成作答计划
    resolve_fn(q) -> (answer_text, source, conf) 或 None
    返回 (plan_list, stats)
    plan_list: [{qid, index, type, stem, letters, source, conf, is_wrong}]
    """
    rng = random.Random(seed if seed is not None else 20261021)
    items = []
    unresolved = []
    for i, q in enumerate(questions):
        if not q.get("options"):
            unresolved.append({"index": i, "stem": q["stem"],
                               "reason": "无选项"})
            continue
        r = resolve_fn(q)
        letters = []
        source = "-"
        conf = 0
        raw = None
        if r:
            raw, source, conf = r
            # 用多选感知的匹配器：bank / std 的答案文本可能用「、」拼了多个选项，
            # 旧代码误用「只匹配单个选项」的 match_option，多选只会留一个字母。
            if isinstance(raw, (list, tuple)):
                # 题库直接给文本列表时，逐条匹配（选项文本内部可能含逗号）
                letters, ok = [], bool(raw)
                for t in raw:
                    c, _c = match_option(t, q["options"])
                    if c:
                        letters.append(c)
                    else:
                        ok = False
                        break
                if ok:
                    letters = sorted(set(letters))
            else:
                letters, ok = match_option_solve(raw, q["options"])
            if not ok:
                letters = []
        if not letters:
            unresolved.append({"index": i, "stem": q["stem"],
                               "reason": "未找到答案",
                               "raw": raw})
            continue
        items.append({
            "qid": q["qid"], "index": i, "type": q["type"],
            "stem": q["stem"], "letters": letters, "source": source,
            "conf": conf, "is_wrong": False, "raw": raw,
            "multi": q["multi"],
            # 记录答案对应的选项文本，供 apply 回写题库、
            # 也便于在选项乱序时二次校验
            "texts": [o["text"] for o in q["options"]
                      if o["choice"] in letters],
        })

    # ---- 控分 ----
    n = len(items)
    wrong_target = 0
    picked_idx = None

    if wrong_ratio is not None:
        wrong_target = max(1, int(round(n * float(wrong_ratio)))) if n else 0
    elif target_score is not None and total_score:
        # 按**每题真实分值**挑最贴近目标的一组题去错（DP，不是贪心）
        scores = [_item_score(it, questions) for it in items]
        gap = sum(scores) - float(target_score)
        if gap > 1e-9:
            picked_idx = _closest_subset(scores, gap, max_n=max(0, n - 1))
            wrong_target = len(picked_idx)

    wrong_target = max(0, min(wrong_target, max(0, n - 1)))
    if wrong_target > 0 and not picked_idx:
        pool = sorted(
            items,
            key=lambda x: (-_item_score(x, questions),
                           0 if x["multi"] else 1))
        chosen = rng.sample(pool, min(wrong_target, len(pool)))
    elif picked_idx:
        chosen = [items[i] for i in picked_idx]
    else:
        chosen = []

    for it in chosen:
        q = questions[it["index"]]
        w = pick_wrong(q, it["letters"], rng)
        if w is None:
            # 这题无法构造错误答案，跳过，保持正确答案
            continue
        it["letters"] = w
        it["is_wrong"] = True
        # 故意错的题要同步更新 texts，否则回写题库会把错答案当成对的
        it["texts"] = [o["text"] for o in q["options"]
                       if o["choice"] in it["letters"]]

    stats = {
        "total": len(questions),
        "resolved": n,
        "unresolved": len(unresolved),
        "wrong": sum(1 for x in items if x["is_wrong"]),
        "by_source": {},
        # 预估得分：满分 - 故意错题的分值之和（每题错即 0 分）
        "est_score": round(
            sum(_item_score(it, questions) for it in items
                if not it["is_wrong"]), 2),
        "full_score": round(sum(_item_score(it, questions) for it in items), 2),
    }
    for it in items:
        stats["by_source"][it["source"]] = \
            stats["by_source"].get(it["source"], 0) + 1
    return items, stats, unresolved


def apply_plan(s, questions, plan_items, params, temp_save=True,
               sleep=0.15, progress=None, workers=1):
    """把作答计划写进服务端。

    默认逐题串行（最稳）；workers>1 时用最多 3 路并发保存，
    交卷仍是最后单独一次请求。
    """
    import time
    by_idx = {it["index"]: it for it in plan_items}
    ok, fail = 0, []
    tasks = []
    for i, q in enumerate(questions):
        if not (q.get("options") or q.get("blanks")):
            continue
        it = by_idx.get(i)
        if not it:
            continue
        pqid = it.get("qid")
        if pqid and str(pqid) != str(q.get("qid")):
            fail.append({"index": i,
                         "msg": "qid 不匹配（计划 %s vs 当前 %s），请重新生成 plan"
                                % (pqid, q.get("qid"))})
            continue
        tasks.append((i, q, it))

    def _one(i, q, it, sess):
        ans_texts = [str(x).strip() for x in (it.get("texts") or []) if str(x).strip()]
        # 主观题（简答/论述/材料分析等）：没有选项，直接把文本写进 answer{qid}{空号}
        if q.get("blanks") and not q.get("options"):
            texts = ans_texts or [""]
            form = build_form(q["fields"], {})
            for k2 in ("type%s" % q["qid"], "score%s" % q["qid"], "blankNum%s" % q["qid"]):
                if k2 in q["fields"]:
                    form[k2] = q["fields"][k2]
            for pos, blank_no in enumerate(q["blanks"]):
                form["answer%s%d" % (q["qid"], blank_no)] = (
                    texts[pos] if pos < len(texts) else texts[-1]
                )
            form["questionId"] = q["qid"]
            form["index"] = str(i)
            try:
                r = submit(sess, form, temp_save=temp_save)
            except Exception as e:
                r = {"status": False, "msg": str(e)[:80]}
            if not r.get("status"):
                return False, str(r.get("msg"))[:80], None
            # 主观题保存后回读校验：平台有时返回 success 但没落库（翻页游标问题），
            # 这里发现没写进去就按失败处理，避免交卷时整卷变空。
            if temp_save:
                try:
                    chk = dict(params)
                    chk["index"] = str(i)
                    chk["questionId"] = q["qid"]
                    resp = sess.get(API_BASE + "/work/phone/doHomeWork",
                                    params=chk, headers=HDRS, timeout=30)
                    saved_txt = ""
                    m = re.search(r'name="answer%s(\d+)"[^>]*>(.*?)</textarea>'
                                  % re.escape(q["qid"]), resp.text, re.S)
                    if m:
                        saved_txt = html_lib.unescape(re.sub(r"<[^>]+>", "", m.group(2)))
                    want = (texts[0] if texts else "").strip()
                    if want and want not in saved_txt:
                        return False, "保存未生效（平台未落库该题答案）", None
                except Exception:
                    pass
            rec = None
            if not it.get("is_wrong"):
                rec = (q["stem"], (texts[0] if texts else ""), it["source"], it["conf"], texts)
            return True, None, rec
        if ans_texts:
            def _nt(x):
                x = str(x)
                x = re.sub(r'^\s*[A-Z][.、．:：]\s*', '', x)
                return re.sub(r'\s+', '', x)
            wanted = {_nt(x) for x in ans_texts}
            matched = [o["choice"] for o in q["options"]
                       if _nt(o.get("text")) in wanted]
            if not matched:
                return False, "答案文本无法匹配当前选项，未提交", None
            if not q.get("multi") and len(matched) > 1:
                matched = matched[:1]
            val = "".join(sorted(set(matched)))
            it["letters"] = list(val)
        else:
            val = "".join(sorted(it["letters"]))
        form = build_form(q["fields"], {q["qid"]: val},
                          multi_qids=[q["qid"]] if q["multi"] else None)
        form["questionId"] = q["qid"]
        form["index"] = str(i)
        try:
            r = submit(sess, form, temp_save=temp_save)
        except Exception as e:
            r = {"status": False, "msg": str(e)[:80]}
        if not r.get("status"):
            return False, str(r.get("msg"))[:80], None
        rec = None
        if not it.get("is_wrong"):
            texts = it.get("texts") or \
                [o["text"] for o in q["options"] if o["choice"] in it["letters"]]
            rec = (q["stem"], val, it["source"], it["conf"], texts)
        return True, None, rec

    used_workers = max(1, min(int(workers or 1), 3))
    if used_workers > 1 and len(tasks) > 1:
        import threading
        local = threading.local()

        def _worker_sess():
            if not hasattr(local, "s"):
                local.s = get_sess()
            return local.s

        with ThreadPoolExecutor(max_workers=used_workers) as pool:
            futures = {
                pool.submit(
                    lambda payload: _one(payload[0], payload[1], payload[2], _worker_sess()),
                    (i, q, it),
                ): (i, q, it)
                for i, q, it in tasks
            }
            for fut in as_completed(futures):
                i, q, it = futures[fut]
                try:
                    good, err, rec = fut.result()
                except Exception as e:
                    good, err, rec = False, str(e)[:80], None
                if good:
                    ok += 1
                    if rec:
                        with BANK_WRITE_LOCK:
                            remember(*rec, course_id=params.get("courseId") or "",
                                     work_id=params.get("workId") or "")
                else:
                    fail.append({"index": i, "msg": err})
                if progress:
                    progress(i, len(questions), it, good)
    else:
        for i, q, it in tasks:
            good, err, rec = _one(i, q, it, s)
            if good:
                ok += 1
                if rec:
                    remember(*rec, course_id=params.get("courseId") or "",
                             work_id=params.get("workId") or "")
            else:
                fail.append({"index": i, "msg": err})
            if progress:
                progress(i, len(questions), it, good)
            if sleep:
                time.sleep(sleep)
    return ok, fail


def wrong_questions(s, questions, params, enc_task="", user_id="", only_wrong=True):
    """读取批阅页，返回错题及平台正确答案（只读）。

    用于交卷返回 stuStatus=5/未达到及格线后，把错题重新交给 AI 重做。
    """
    uid = user_id
    if not uid:
        for c in s.cookies:
            if c.name in ("_uid", "UID"):
                uid = c.value
                break
    course_id = str(params.get("courseId") or "")
    class_id = str(params.get("classId") or "")
    work_id = str(params.get("workId") or "")
    aq, err = get_answer_url(s, course_id, class_id, work_id, enc_task, uid)
    if err or not aq:
        return [], "拿不到 answer URL"
    waid = (parse_qs(aq).get("workAnswerId") or [""])[0]
    if not waid:
        return [], "answer URL 缺少 workAnswerId"
    try:
        std, _html, warn = std_answers(
            s, course_id, class_id, work_id, waid,
            enc_task=enc_task, user_id=uid)
    except Exception as e:
        return [], "读取批阅页失败: %s" % str(e)[:120]
    if not std:
        return [], "批阅页没有标准答案（作业可能尚未批阅）"
    out = []
    for i, q in enumerate(questions or [], start=1):
        v = std.get(i) or {}
        letters = v.get("letters") or []
        mine = v.get("mine") or []
        if not letters:
            continue
        if only_wrong and sorted(letters) == sorted(mine):
            continue
        options = []
        for opt in (q.get("options") or []):
            options.append({
                "choice": opt.get("choice"),
                "text": opt.get("text"),
            })
        out.append({
            "qid": str(q.get("qid") or ""),
            "index": i,
            "stem": q.get("stem") or "",
            "type": q.get("type") or "",
            "options": options,
            "myLetters": "".join(mine),
            "correctLetters": "".join(letters),
            "correctTexts": v.get("texts") or [],
        })
    return out, (warn or "")


def review_fix_items(s, questions, params, enc_task="", user_id=""):
    """把批阅页正确答案转成当前题目的作答计划项（按文本匹配，避免乱序）。

    返回 (items, missing, warn)。missing 非空时不要提交，避免残缺卷。
    """
    review, warn = wrong_questions(
        s, questions, params, enc_task=enc_task, user_id=user_id,
        only_wrong=False)
    if not review:
        return None, ["批阅页没有可用的正确答案"], warn
    by_qid = {str(x.get("qid")): x for x in review}
    items, missing = [], []
    for i, q in enumerate(questions or []):
        qid = str(q.get("qid") or "")
        rev = by_qid.get(qid)
        if not rev:
            missing.append("Q%d 无批阅答案" % (i + 1))
            continue
        opts = q.get("options") or []
        picked = []
        texts = [str(t).strip() for t in (rev.get("correctTexts") or []) if str(t).strip()]
        if texts:
            def _n(t):
                t = str(t)
                t = re.sub(r'^\s*[A-Z][.、．:：]\s*', '', t)
                return re.sub(r'\s+', '', t)
            wanted = {_n(t) for t in texts}
            picked = [o.get("choice") for o in opts if _n(o.get("text")) in wanted]
        if not picked:
            missing.append("Q%d 答案文本无法匹配当前选项" % (i + 1))
            continue
        if not q.get("multi") and len(picked) > 1:
            picked = picked[:1]
        picked = sorted(set(picked))
        picked_texts = [o.get("text") or "" for o in opts
                        if o.get("choice") in picked]
        items.append({
            "qid": qid, "index": i, "type": q.get("type") or "",
            "stem": q.get("stem") or "", "letters": picked,
            "texts": picked_texts,
            "source": "review", "conf": 100, "is_wrong": False,
            "raw": "".join(picked), "multi": bool(q.get("multi")),
        })
    if missing:
        return None, missing, warn
    return items, [], warn


def commit_work(s, questions, params, timeout=60, enc_task="", user_id="",
                answers=None):
    """正式交卷。

    ⚠️ 这是本项目最易做错的一步，务必看清下面的历史。

    【曾经的做法（错的）】
    用第 1 题的页面字段当骨架，答案传空字符串，tempSave=false 提交。
    服务端返回 {'msg': 'success！', 'stuStatus': 5, 'status': True}，
    看着像成功，**其实根本没交卷**。

    【为什么能判断它是假成功】
    1. 服务端 answer URL 的 status 仍是 5（真交卷应为 1）
    2. 平台作业列表仍显示「待重做」，并带剩余时间
    3. 页面 JS 里 stuStatus 的分支写得很清楚：
         if (response.stuStatus == 5) { 弹「返回重做」，重新打开答题页 }
         else { 显示「提交成功」，退出 }
       —— 5 是「没交成，让你重做」，4 才是成功。

    【现在的做法（对的）】
    官方页面交卷是 $('#submitTest').serialize()，即提交**当前页完整表单**，
    其中包含该题的真实答案、encWork、workRelationAnswerId 等隐藏域。
    所以这里用**最后一题页面的完整 fields + 该题真实答案**去交卷。
    answers 是 {qid: 'ABC'} 形式的答案表，由调用方从作答计划传入。

    【判据】
    只看返回体的 status/msg 不够（stuStatus=5 时它们也都是"成功"样）。
    真正的判据是交卷后 answer URL 的 status 变成 1。
    本函数会自己回查一次，`status=1` 才算成功。

    返回 (成功与否, 服务端原始响应或说明)。
    """
    qs = [q for q in questions if q.get("options") or q.get("blanks")]
    if not qs:
        return False, {"msg": "没有可用于交卷的题目"}

    # 用最后一题：它的 fields 里带着最新一轮保存后的隐藏域（encWork 等），
    # 且答案字段名与题型（单选 answer{qid} / 多选 answers{qid}）完全对应。
    last = qs[-1]
    idx = len(qs) - 1
    answers = answers or {}
    # 保存答案后平台可能刷新隐藏字段（encWork / workRelationAnswerId 等），
    # 直接拿加载题目时的旧 fields 交卷，会让部分账号返回 stuStatus=5。
    # 交卷前重新请求最后一题页面，取最新 fields。
    try:
        fresh_index = last.get("index")
        p = dict(params)
        p["index"] = str(fresh_index if fresh_index is not None else idx)
        fresh_r = s.get(
            API_BASE + "/work/phone/doHomeWork",
            params=p,
            headers=HDRS,
            allow_redirects=True,
            timeout=30,
        )
        fresh = parse_question(fresh_r.text)
        if (fresh.get("qid") == str(last.get("qid"))
                and (fresh.get("options") or fresh.get("blanks"))):
            last = fresh
    except Exception:
        pass
    val = answers.get(last["qid"]) or answers.get(str(last["qid"])) or ""
    if last.get("blanks") and not last.get("options"):
        # 主观题：把文本塞进 answer{qid}{空号}，不能用选项字母那套
        texts = [str(x) for x in val] if isinstance(val, (list, tuple)) else ([str(val)] if val else [])
        form = build_form(last["fields"], {})
        for _k in ("type%s" % last["qid"], "score%s" % last["qid"],
                   "blankNum%s" % last["qid"]):
            if _k in (last.get("fields") or {}):
                form[_k] = last["fields"][_k]
        for _pos, _blank in enumerate(last["blanks"]):
            form["answer%s%d" % (last["qid"], _blank)] = (
                texts[_pos] if _pos < len(texts) else (texts[-1] if texts else "")
            )
    else:
        form = build_form(last["fields"], {last["qid"]: val},
                          multi_qids=[last["qid"]] if last.get("multi") else None)
    form["questionId"] = last["qid"]
    page_index = last.get("index")
    # 用页面进度条给出的真实页号（0-based），不要用 len(qs)-1：
    # 一旦卷面混有未支持题型、解析题数少于实际题数，len(qs)-1 会错位。
    form["index"] = str(page_index if page_index is not None else idx)
    form["tempSave"] = "false"
    try:
        r = submit(s, form, temp_save=False, timeout=timeout)
    except Exception as e:
        return False, {"msg": str(e)[:120]}

    # 已经交过了也算成功（幂等）
    msg = str(r.get("msg") or "")
    if not r.get("status") and "作业已完成" in msg:
        return True, r

    def _query_status():
        """回查 answer URL 的 status；查询失败返回 None。"""
        uid = user_id
        if not uid:
            for c in s.cookies:
                if c.name in ("_uid", "UID"):
                    uid = c.value
                    break
        aq, aerr = get_answer_url(
            s, params.get("courseId", ""), params.get("classId", ""),
            params.get("workId", ""), enc_task, uid)
        if aerr or not aq:
            return None
        vals = parse_qs(aq).get("status") or []
        return vals[0] if vals else None

    # 关键：回查 answer URL，只有 status=1 才是真交卷。
    # 返回体里的 status=True / 'success！' 在 stuStatus=5 时同样出现，不可信。
    try:
        st = _query_status()
    except Exception:
        st = None
    if st == "1":
        return True, r
    if st and st != "1":
        # 服务端说 stuStatus=4（成功）但 URL 仍非 1：可能是瞬时缓存，重查一次。
        if str(r.get("stuStatus")) == "4":
            try:
                time.sleep(1.0)
                st2 = _query_status()
            except Exception:
                st2 = None
            if st2 == "1":
                return True, r
            return False, {
                "msg": ("交卷状态不一致：answer URL status=%s，"
                        "但服务端 stuStatus=4。请用 list / status 人工确认。"
                        % (st2 or st)),
                "server": r}
        if str(r.get("stuStatus")) == "5" or st == "5":
            return False, {
                "msg": "成绩未达到合格线，平台要求重做",
                "server": r}
        return False, {
            "msg": ("交卷未生效（answer URL 仍为 status=%s，"
                    "真交卷应为 status=1）" % st),
            "server": r}
    # 回查失败时退回看 stuStatus：4 是成功，5 是"回炉重做"
    if str(r.get("stuStatus")) == "4":
        return True, r
    if str(r.get("stuStatus")) == "5":
        return False, {
            "msg": "成绩未达到合格线，平台要求重做",
            "server": r}
    # 回查失败 + 没有 stuStatus → 无法确认。此时绝不能把服务端原响应
    # （msg 常为 'success！'、status=True）直接当结果返回，调用方会误报成功。
    return False, {
        "msg": ("交卷结果无法确认（answer URL 回查失败，且响应里没有 stuStatus）。"
                "请用 list 看状态、或用 status 查答案 URL 的 status 确认。")
              ,
        "server": r}


# ====================================================================
# 来自 cx.py —— CLI 主体
# ====================================================================

"""学习通作业工具 CLI

用法：
  python3 cx.py banksize                       # 看本地题库有多少条
  python3 cx.py list                           # 课程 + 待办作业
  python3 cx.py paper <courseId> <workId> <enc_task>   # 只读题目，导出 JSON
  python3 cx.py solve <courseId> <workId> <enc_task>   # 生成作答计划（不提交）
  python3 cx.py apply <courseId> <workId> <enc_task>   # 只保存答案（tempSave=true）
  python3 cx.py apply ... --commit              # 正式交卷（危险）

控分参数（政治类课程会被拒绝）：
  --score 85           目标分数（按每题真实分值 DP 选最贴近的一组错题）
  --wrong 3            直接指定错几题
  --seed 4403          随机种子（不同种子错不同的题）
  --no-search          只用本地题库，不联网搜索

注意：「示例课程A」「马克思主义基本原理」「中国近现代史纲要」
这类政治课**不允许控分**（要求全对），传 --score/--wrong 会被直接拒绝。
关键词在 NO_CONTROL_WORDS，可用同目录 no_control.json 覆盖。
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, HERE)

# 政治类课程禁止控分。课程名命中任一关键词就拒绝 --score / --wrong。
# 这类课通常要求全对才算通过，故意错题会导致成绩不达标。
# 可用同目录下的 no_control.json 覆盖，例如：
#   {"words": ["思想道德", "马克思主义", "近代史", "毛泽东", "政策"]}
_DEFAULT_NO_CONTROL = [
    "思想道德", "马克思主义", "近代史", "现代史", "党史",
    "毛泽东", "习近平", "政策", "中国特色社会主义",
    "政治", "法治", "思政",
]


def _load_no_control_words():
    p = os.path.join(HERE, "no_control.json")
    if os.path.exists(p):
        try:
            d = json.load(open(p, encoding="utf-8"))
            w = d.get("words")
            if isinstance(w, list) and w:
                return [str(x) for x in w]
        except Exception:
            pass
    return list(_DEFAULT_NO_CONTROL)


NO_CONTROL_WORDS = _load_no_control_words()


def get_sess():
    return new_session()


def cmd_inbox(args):
    """历史作业总览：把课程里所有作业的分数/状态/重做次数一次性列出来。

    这等价于「收件箱里能看到的作业」，但走的是作业列表接口，
    不需要通知接口那套签名（_c_0_ / token / inf_enc），稳定得多。
    """
    s = get_sess()
    cs = list_courses(s)
    if args.course_id:
        cs = [c for c in cs if str(c["courseId"]) == str(args.course_id)]
        if not cs:
            print("❌ 没找到课程 %s" % args.course_id)
            return 1

    rows = []
    name_of = {c["courseId"]: c["name"] for c in cs}
    # stu-work 是「全部待办」，不按课程过滤 —— 只请求一次，按自带的 courseId 归位
    try:
        pending = fetch_all_pending(s)
    except Exception as e:
        print("读取失败: %s" % str(e)[:60])
        return 1
    if args.course_id:
        pending = [it for it in pending
                   if str(it.get("courseId")) == str(args.course_id)]
    for it in pending:
        cid = it.get("courseId") or ""
        cname = name_of.get(cid) or ("未知课程(%s)" % cid)
        wid = it.get("workId")
        cpi = get_cpi(s, cid, class_id=it.get("classId") or "") if cid else None
        clz = it.get("classId") or ""
        d = {}
        if cpi and clz and not args.no_detail:
            d = work_detail(s, cid, clz, wid, cpi)
        score = d.get("score")
        score_src = "detail" if score not in (None, "") else ""
        # --scores：详情页没有分数时，去批阅页累加每题得分
        if getattr(args, "scores", False) and not score_src:
            wa = ""
            m = re.search(r"[?&]answerId=(\d+)",
                          (d.get("url") or "") + " " + (d.get("view_url") or ""))
            if m:
                wa = m.group(1)
            if not wa:
                # 详情页没带 answerId，用 --work-answer-id 或从作答URL里找
                wa = getattr(args, "work_answer_id", "") or ""
            if wa and cid and clz:
                sc, _det = review_score(s, cid, clz, wid, wa)
                if sc is not None:
                    score = sc
                    score_src = "review"
        rows.append({
            "course": cname,
            "courseId": cid,
            "classId": clz,
            "cpi": cpi,
            "title": it.get("title", ""),
            "list_status": it.get("status", ""),
            "workId": wid,
            "enc_task": it.get("enc_task", ""),
            "score": score,
            "score_src": score_src,
            "can_redo": d.get("can_redo"),
            "redo_left": d.get("redo_left"),
            "detail_error": d.get("error"),
        })

    if not rows:
        print("没有找到任何作业")
        return 0

    print("=== 历史作业（%d 份）===" % len(rows))
    for r in rows:
        score = r["score"] if r["score"] not in (None, "") else "—"
        redo = ""
        if r["can_redo"]:
            redo = "  可重做(剩%s次)" % (r["redo_left"] if r["redo_left"] is not None else "?")
        err = "  ⚠️%s" % r["detail_error"] if r.get("detail_error") else ""
        src = ""
        if r.get("score_src") == "review":
            src = "(批阅页累加)"
        print()
        print("%s" % r["title"])
        print("  课程: %s" % r["course"][:26])
        print("  状态: %s   分数: %s%s%s%s" % (r["list_status"], score, src, redo, err))
        print("  workId=%s  classId=%s  cpi=%s" % (r["workId"], r["classId"], r["cpi"]))
        print("  enc_task=%s" % r["enc_task"])

    out = args.out or os.path.join(DATA_DIR, "inbox.json")
    json.dump(rows, open(out, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print()
    print("已保存 %s" % out)
    return 0


def cmd_list(args):
    s = get_sess()
    cs = list_courses(s)
    print("=== 课程（%d 门）===" % len(cs))
    for c in cs:
        print("  %-32s cid=%s clz=%s" % (c["name"][:30], c["courseId"],
                                         c["clazzId"]))
    print()
    # 注意：stu-work 是「全部待办」，不按课程过滤（实测传假 courseId 也返回同样数据）。
    # 所以只请求一次，再按每条作业自带的 courseId 归位 —— 否则会误报「每门课都有一堆作业」。
    try:
        items = fetch_all_pending(s)
    except Exception as e:
        print("=== 待办作业 ===\n  读取失败: %s" % str(e)[:60])
        return 0
    by_course = {}
    for it in items:
        by_course.setdefault(it.get("courseId") or "", []).append(it)
    if not items:
        print("=== 待办作业 ===\n  （无）")
        return 0
    name_of = {c["courseId"]: c["name"] for c in cs}
    print("=== 待办作业（共 %d 份）===" % len(items))
    for cid, its in sorted(by_course.items(),
                           key=lambda kv: name_of.get(kv[0], "zzz")):
        nm = name_of.get(cid) or ("未知课程(%s)" % (cid or "无 courseId"))
        print("  %s:" % nm[:28])
        for it in its:
            print("    [%s] %s  workId=%s  enc=%s" % (
                it.get("status"), it.get("title", "")[:20],
                it.get("workId"), it.get("enc_task", "")[:12]))


def _load(args):
    s = get_sess()
    uid = args.user_id
    if not uid:
        for c in s.cookies:
            if c.name in ("_uid", "UID"):
                uid = c.value
                break
    qs, err = None, None
    params, qs, err = load_paper(
        s, args.course_id, args.class_id, args.work_id, args.enc_task, uid,
        workers=4)
    return s, params, qs, err


def cmd_status(args):
    s = get_sess()
    cpi = args.cpi or get_cpi(s, args.course_id, class_id=args.class_id)
    if not cpi:
        print("❌ 拿不到 cpi，请用 --cpi 指定（cx.py list 里能看到）")
        return 1
    d = work_detail(s, args.course_id, args.class_id, args.work_id, cpi)
    if d.get("error"):
        print("❌ %s" % d["error"])
        return 1
    print("cpi: %s" % cpi)
    print("分数: %s" % (d.get("score") or "(未提交或无分数)"))
    print("可重做: %s" % ("是" if d.get("can_redo") else "否"))
    print("剩余重做次数: %s" % d.get("redo_left"))
    print("有查看详情: %s" % ("是" if d.get("has_look") else "否"))
    if d.get("view_url"):
        print("作答URL: %s" % d["view_url"][:120])
    return 0


def _resolve_cpi(s, args):
    cpi = getattr(args, "cpi", None) or get_cpi(s, args.course_id, class_id=args.class_id)
    return str(cpi) if cpi else None


def cmd_redo(args):
    s = get_sess()
    cpi = _resolve_cpi(s, args)
    if not cpi:
        print("❌ 拿不到 cpi（redo 不带 cpi 必然失败），请用 --cpi 指定")
        return 1
    detail = work_detail(s, args.course_id, args.class_id, args.work_id, cpi) or {}
    if detail.get("error"):
        print("❌ 这份作业已过时效或页面已失效，申请重做失败：%s"
              % detail.get("error"))
        return 1
    if detail.get("can_redo") is False:
        print("❌ 平台当前没有开放重做，申请重做失败（这份作业可能已过时效）")
        return 1
    if detail.get("redo_left") is not None and detail.get("redo_left") <= 0:
        print("❌ 重做次数已用完，申请重做失败")
        return 1
    wa = args.work_answer_id
    if not wa:
        m = re.search(r"[?&]answerId=(\d+)", detail.get("url") or "")
        if not m and detail.get("view_url"):
            m = re.search(r"[?&]answerId=(\d+)", detail["view_url"])
        if m:
            wa = m.group(1)
            print("自动取到 workAnswerId=%s" % wa)
        else:
            print("❌ 需要 --work-answer-id（详情页没有 answerId）")
            return 1
    if not args.yes:
        print("⚠️ 重做会覆盖上一次作答记录，确认请加 --yes")
        print("   cpi=%s workAnswerId=%s" % (cpi, wa))
        return 1
    ok, data = redo(s, args.course_id, args.class_id,
                          args.work_id, wa, cpi=cpi)
    print("重做申请: %s" % ("✅ 成功" if ok else "❌ 失败"))
    print("  返回: %s" % data)
    if ok:
        print("  提示: 重做后作业变为「未提交」，需要重新作答并交卷")
    return 0 if ok else 1


def cmd_std(args):
    """读取批阅页上的标准答案（需作业已提交）。"""
    s = get_sess()
    wa = args.work_answer_id
    if not wa:
        cpi = _resolve_cpi(s, args)
        d = work_detail(s, args.course_id, args.class_id,
                              args.work_id, cpi) if cpi else {}
        m = re.search(r"[?&]answerId=(\d+)", d.get("url") or "")
        if m:
            wa = m.group(1)
            print("自动取到 workAnswerId=%s" % wa)
        else:
            print("❌ 需要 --work-answer-id")
            return 1
    res, html, warn = std_answers(
        s, args.course_id, args.class_id, args.work_id, wa,
        times=args.times, enc_task=args.enc_task, user_id=args.user_id)
    if res is None:
        print("❌ 页面没有「教师批阅」块，作业可能尚未提交或未批阅")
        return 1

    # 刚交卷时批阅页可能还没生成「我的答案」，stuAnswerContent 会是空的。
    # 此时按「我的=(空)」判错就是误报 —— 实测刚提交完立刻跑 std，
    # 全部题目都显示「我的=(空)」，等几秒后重跑就全对。
    # 判据：有题能取到 letters（说明批阅数据是有的），但 mine 全空。
    # 这不是「真的全没作答」，而是「我的答案字段尚未生成」，重试即可。
    for _try in range(3):
        has_letters = sum(1 for v in res.values() if v.get("letters"))
        has_mine = sum(1 for v in res.values() if v.get("mine"))
        if not has_letters or has_mine:
            break
        if _try == 0:
            print("⏳ 批阅数据还没生成完整（我的答案全空），等 3 秒重试...")
        time.sleep(3)
        res2, html2, warn2 = std_answers(
            s, args.course_id, args.class_id, args.work_id, wa,
            times=args.times, enc_task=args.enc_task, user_id=args.user_id)
        if res2:
            res, html, warn = res2, html2, warn2
            has_mine2 = sum(1 for v in res.values() if v.get("mine"))
            if has_mine2:
                print("✅ 重试后已取到完整批阅数据")
                break

    if warn:
        print("⚠️  %s" % warn)
        print()
    ok = [k for k in sorted(res) if res[k]["ok"] is True]
    bad = [k for k in sorted(res) if res[k]["ok"] is False]
    unknown = [k for k in sorted(res) if res[k]["ok"] is None]
    n_ans = sum(1 for k in sorted(res) if res[k]["letters"])
    if n_ans == 0:
        print("❌ 批阅页没有任何标准答案（作业尚未交卷/未批阅）。")
        print("   首次答题是正常现象：标准答案要等提交后才出现。")
        print("   此时请用 `prompt` 导出题目给 AI 作答，或走本地题库。")
        if unknown:
            print("   （本页 %d 道题全部无法判定对错，不作参考）" % len(unknown))
        if args.out:
            json.dump({str(k): v for k, v in res.items()},
                      open(args.out, "w", encoding="utf-8"),
                      ensure_ascii=False, indent=1)
            print("   已导出原样数据: %s" % args.out)
        return 1
    print("题数: %d   对: %d   错: %d%s" % (
        len(res), len(ok), len(bad),
        ("   未判定: %d" % len(unknown)) if unknown else ""))
    if bad:
        print("错题号: %s" % bad)
    print()
    for k in sorted(res):
        v = res[k]
        if v["ok"] is True:
            flag = "对"
        elif v["ok"] is False:
            flag = "错"
        else:
            flag = "?"
        print("%2d [%s] 正确=%-6s 我的=%-6s %s" % (
            k, flag, ",".join(v["letters"]),
            ",".join(v["mine"]) or "(空)",
            " | ".join(v["texts"])[:60]))
    if args.out:
        json.dump({str(k): v for k, v in res.items()},
                  open(args.out, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        print("\n已导出: %s" % args.out)
    return 0


def cmd_paper_name(args):
    """按中文课程名/作业名读取题目，省去先查 courseId/workId 的步骤。

    只给课程名时列出该课程下全部历史/待办作业；再给作业名才读取题目。
    """
    s = get_sess()
    cs = list_courses(s)
    pending = fetch_all_pending(s)
    name_of = {c["courseId"]: c["name"] for c in cs}
    course_name = (args.course_name or "").strip()
    work_title = (args.work_title or "").strip()

    def cname(it):
        return (name_of.get(str(it.get("courseId")), "")
                or (it.get("courseName") or "")).strip()

    def same_course(it):
        cn = cname(it)
        return cn == course_name or (course_name and course_name in cn)

    course_items = [it for it in pending if same_course(it)]
    if not course_items:
        names = "、".join(sorted({c.get("name") or "" for c in cs
                                  if c.get("name")}))
        print("❌ 没找到课程「%s」。可选：%s" % (course_name, names or "无"))
        return 1

    def show_menu(items, header):
        print(header)
        for i, it in enumerate(items, start=1):
            rem = it.get("remaining") or ""
            print("  %d) [%s] %s%s" % (
                i, (it.get("status") or "?").strip(),
                (it.get("title") or "").strip() or "?",
                ("  " + rem) if rem else "",
            ))

    def choose(items, label):
        n = getattr(args, "pick", None)
        if n is None:
            try:
                raw = input("%s，输入序号（直接回车退出）: " % label).strip()
            except EOFError:
                raw = ""
            if not raw:
                print("已取消。非交互环境可加 --pick 序号。")
                return None
            try:
                n = int(raw)
            except ValueError:
                print("❌ 序号必须是数字")
                return None
        if not (1 <= n <= len(items)):
            print("❌ 序号超出范围（1-%d）" % len(items))
            return None
        return items[n - 1]

    if not work_title:
        show_menu(course_items, "课程「%s」下共 %d 份作业："
                  % (course_name, len(course_items)))
        item = choose(course_items, "选择要读取的作业")
        if item is None:
            return 0
    else:
        exact = [it for it in course_items
                 if (it.get("title") or "").strip() == work_title]
        cands = exact or [it for it in course_items if work_title in (it.get("title") or "")]
        if not cands:
            print("❌ 没找到作业「%s」。可选：" % work_title)
            for it in course_items:
                print("  [%s] %s" % ((it.get("status") or "?").strip(),
                                     (it.get("title") or "").strip() or "?"))
            return 1
        if len(cands) == 1 and getattr(args, "pick", None) is None:
            item = cands[0]
        else:
            show_menu(cands, "作业「%s」匹配到 %d 份，请选择："
                      % (work_title, len(cands)))
            item = choose(cands, "选择要读取的作业")
            if item is None:
                return 0
    course_id = str(item.get("courseId") or "")
    class_id = str(item.get("classId") or "")
    work_id = str(item.get("workId") or "")
    enc_task = str(item.get("enc_task") or "")
    if not (course_id and class_id and work_id):
        print("❌ 找到作业但缺少 course/class/work 参数")
        return 1
    print("已选中: %s / %s" % (
        name_of.get(course_id, course_id),
        item.get("title") or work_id,
    ))
    print("  courseId=%s classId=%s workId=%s" % (course_id, class_id, work_id))
    ns = argparse.Namespace(
        course_id=course_id,
        class_id=class_id,
        work_id=work_id,
        enc_task=enc_task,
        user_id=args.user_id,
        out=args.out,
    )
    return cmd_paper(ns)


def cmd_paper(args):
    s, params, qs, err = _load(args)
    if err:
        print("❌ %s" % err)
        return 1
    print("题目数: %d" % len(qs))
    # 已交卷的作业，页面回显的 selected 不是本次提交的答案（实测：
    # 交卷后 paper 显示第 1 题选中 A，但批阅页 std 显示「我的答案=D」，
    # 平台判 D 为对 —— 说明 selected 读的是别的记录）。
    # 这里只在「有题目带 selected」时提醒一次，避免有人拿它当提交结果。
    if any(q.get("selected") for q in qs):
        print("（注：选项后的 * 是页面回显，已交卷时不一定等于本次提交的答案；"
              "查真实作答请用 std）")
    for q in qs:
        print()
        print("[%s] 第%s/%s题  qid=%s" % (q["type"], (q["index"] or 0) + 1,
                                       q["total"], q["qid"]))
        print("  %s" % q["stem"])
        for o in q["options"]:
            mark = " *" if o["choice"] in (q["selected"] or "") else ""
            # text 已在 parse_question 里清洗过（去了字母前缀和「已选择」），
            # 这里直接用；raw_text 只在排查问题时才需要
            print("    %s. %s%s" % (o["choice"], o["text"], mark))
    if args.out:
        json.dump(qs, open(args.out, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        print("\n已导出: %s" % args.out)
    return 0


def norm(t):
    """归一化选项文本：去字母前缀、去已选择、去空白与标点差异。"""
    t = str(t)
    t = re.sub(r'\u5df2\u9009\u62e9', '', t)          # 已选择
    t = re.sub(r'^\s*[A-Z][.\u3001\uff0e:：]\s*', '', t)  # 开头 A. 之类
    t = t.replace('\u3001', '').replace('\uff0c', ',').replace(' ', '')
    t = t.replace('\u201c', '"').replace('\u201d', '"')
    t = t.replace('\u2018', "'").replace('\u2019', "'")
    t = re.sub(r'[,.]$', '', t)
    return t.strip()


def match_option(target, options):
    """在 options 里找与 target 文本相符的 choice。

    匹配分三级，越靠前越可信：
      1. 归一化后完全相等 -> 100% 确定
      2. 互为子串 -> 取**长度最接近**的一个。不能直接取第一个命中，
         否则同一题里同时有「社会主义」和「中国特色社会主义」时会错配
         （实测第 1、12 题就有这种组合）。
      3. 最长公共前缀 >= max(4, len//2) -> 兜底
    返回 (choice, 置信度)；找不到返回 (None, 0)。
    """
    tn = norm(target)
    if not tn:
        return None, 0

    # 1) 完全相等
    for o in options:
        if norm(o['text']) == tn:
            return o['choice'], 100

    # 2) 互为子串：取长度差最小的
    cands = []
    for o in options:
        on = norm(o['text'])
        if not on:
            continue
        if tn in on or on in tn:
            # 长度越接近越可信；完全等长的互为子串其实不可能（已被 1 拦掉）
            cands.append((abs(len(on) - len(tn)), o['choice']))
    if cands:
        cands.sort()
        gap, choice = cands[0]
        # 若存在多个同样接近的候选，说明有歧义，放弃
        if len(cands) > 1 and cands[1][0] == gap:
            return None, 0
        return choice, 90

    # 3) 最长公共前缀
    best, score = None, 0
    tie = False
    for o in options:
        on = norm(o['text'])
        n = 0
        for a, b in zip(tn, on):
            if a != b:
                break
            n += 1
        if n > score:
            best, score, tie = o['choice'], n, False
        elif n == score and n > 0:
            tie = True
    if best and not tie and score >= max(4, len(tn) // 2):
        return best, 60
    return None, 0


def cmd_plan(args):
    """生成作答计划（解决 randomOptions 选项乱序）。

    取答案的优先级：
      1. 批阅页（std）的**答案文本** —— 最权威
      2. 本地题库 ans_bank.json 里存的**答案文本**
      3. 本地题库的**字母** —— 仅当选项顺序与上次一致时才对，风险最高
    """
    s, params, qs, err = _load(args)
    if err:
        print("❌ %s" % err)
        return 1

    std = None
    std_note = ""
    if args.work_answer_id:
        std, _h, _w = std_answers(
            s, args.course_id, args.class_id, args.work_id,
            args.work_answer_id, times=args.times,
            enc_task=args.enc_task, user_id=args.user_id)
        # 首次答题时批阅页会返回「一堆空答案」而不是 None，
        # 必须按「有没有真答案」判空，否则会误报「来源=批阅页」
        if std is not None and not any(v.get("letters") for v in std.values()):
            std = None
            std_note = "批阅页无标准答案（作业未交卷），已跳过"
    else:
        std_note = "未传 --work-answer-id，跳过批阅页"

    bank = load_bank()
    items, failed = [], []
    by_source = {}

    for i, q in enumerate(qs, start=1):
        texts, src, conf = [], None, 0
        raw = {}          # 每轮必须重置，否则会带上一轮的值
        # 1) 批阅页文本
        v = (std or {}).get(i) or {}
        if v.get("texts"):
            texts, src, conf = list(v["texts"]), "std-text", 100
        else:
            # 2) 本地题库
            hit = search_local(q["stem"], bank)
            if hit:
                raw = hit.get("raw") or {}
                if raw.get("texts"):
                    texts, src, conf = list(raw["texts"]), "bank-text", 95
                elif raw.get("answer"):
                    # 3) 只有字母，选项顺序变了就可能错，置信度标低
                    src, conf = "bank-letter", 70
        if src is None:
            failed.append((i, "题库未命中"))
            continue
        if src == "bank-letter":
            valid = set(o["choice"] for o in q["options"])
            letters = [c for c in re.sub(r"[^A-Z]", "", raw.get("answer", ""))]
            # 题库里的字母必须都在当前选项范围内，否则不可信
            if not letters or not set(letters).issubset(valid):
                failed.append((i, "题库字母超出当前选项范围: %s" % raw.get("answer")))
                continue
            picked = sorted(set(letters))
            items.append({
                "qid": q["qid"], "index": q.get("index"), "type": q["type"],
                "stem": q["stem"], "letters": picked, "texts": [],
                "source": src, "conf": conf, "is_wrong": False,
                "raw": "".join(picked), "multi": bool(q.get("multi")),
            })
            by_source[src] = by_source.get(src, 0) + 1
            continue

        picked, miss = [], []
        for t in texts:
            c, mconf = match_option(t, q["options"])
            if c:
                picked.append(c)
            else:
                miss.append(t[:16])
        picked = sorted(set(picked))
        if not picked:
            failed.append((i, "文本未匹配: %s" % ", ".join(miss)[:30]))
            continue
        if miss:
            failed.append((i, "部分未匹配: %s" % ", ".join(miss)[:30]))
            continue
        items.append({
            "qid": q["qid"], "index": q.get("index"), "type": q["type"],
            "stem": q["stem"], "letters": picked, "texts": texts,
            "source": src, "conf": conf, "is_wrong": False,
            "raw": "".join(picked), "multi": bool(q.get("multi")),
        })
        by_source[src] = by_source.get(src, 0) + 1

    plan = {"items": items, "unresolved": failed,
            "stats": {"total": len(qs), "resolved": len(items),
                      "unresolved": len(qs) - len(items), "wrong": 0,
                      "by_source": by_source}}
    path = args.out or os.path.join(DATA_DIR, "plan.json")
    json.dump(plan, open(path, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    print("已生成 %s：%d/%d 题" % (path, len(items), len(qs)))
    if by_source:
        print("答案来源: %s" % ", ".join(
            "%s=%d" % (k, v) for k, v in sorted(by_source.items())))
    if std_note:
        print("提示: %s" % std_note)
    if failed:
        print("⚠️ 未解决 %d 条:" % len(failed))
        for f in failed:
            print("   题%d %s" % f)
    return 0


def cmd_prompt(args):
    """导出给 agent 的标准题目清单（JSON），方便 AI 或 agent 自己作答。"""
    s, params, qs, err = _load(args)
    if err:
        print("❌ %s" % err)
        return 1
    bank = load_bank()
    out = []
    for i, q in enumerate(qs, start=1):
        hit = search_local(q["stem"], bank)
        bank_hit = None
        bank_hit_texts = []
        bank_hit_risk = False
        if hit:
            raw = hit.get("raw") or {}
            texts = [str(t) for t in (raw.get("texts") or []) if str(t).strip()]
            if texts:
                letters, miss = [], []
                for t in texts:
                    c, _conf = match_option(t, q["options"])
                    if c:
                        letters.append(c)
                    else:
                        miss.append(t)
                if letters and not miss:
                    # 题库存的是「上次页面的选项文本」，这里映射到**当前页**的字母。
                    # randomOptions 会打乱选项顺序，直接抄题库里的旧字母会答错。
                    bank_hit = "".join(sorted(set(letters)))
                    bank_hit_texts = texts
                else:
                    # 文本对不上（脏数据/选项变了）时，不给出可能错误的字母
                    bank_hit_risk = True
            elif raw.get("answer"):
                # 只有旧字母，无法确认是否对应当前页选项，标风险
                bank_hit = raw.get("answer")
                bank_hit_risk = True
        out.append({
            "no": i,
            "qid": q["qid"],
            "type": q["type"],
            "multi": bool(q.get("multi")),
            "stem": q["stem"],
            "options": [{"choice": o["choice"], "text": o["text"]}
                        for o in q["options"]],
            "bank_hit": bank_hit,
            "bank_hit_texts": bank_hit_texts,
            "bank_hit_risk": bank_hit_risk,
        })
    path = args.out or os.path.join(DATA_DIR, "prompt.json")
    json.dump(out, open(path, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    hit = sum(1 for x in out if x["bank_hit"])
    risk = sum(1 for x in out if x["bank_hit_risk"])
    print("已导出 %s：%d 题（本地题库命中 %d%s）" % (
        path, len(out), hit, ("，其中 %d 题字母有风险" % risk) if risk else ""))
    print("请填写答案文件后用：cx.py solve ... --answers <文件>")
    return 0


def cmd_solve(args):
    s, params, qs, err = _load(args)
    if err:
        print("❌ %s" % err)
        return 1

    # 政治类课程禁止控分：这类课通常要求全对才算通过，
    # 故意错题会导致成绩不达标、状态卡在「待重做」。
    if (args.score is not None or args.wrong is not None):
        cname = ""
        try:
            for c in list_courses(s):
                if str(c["courseId"]) == str(args.course_id):
                    cname = c["name"]
                    break
        except Exception:
            pass
        hit = [k for k in NO_CONTROL_WORDS if k in cname]
        if hit:
            print("❌ 该课程是政治类（%s），禁止控分。" % cname)
            print("   命中关键词: %s" % "、".join(hit))
            print("   这类课程通常要求全对才能通过，故意错题会导致不达标。")
            print("   去掉 --score / --wrong 重跑即可（默认全对）。")
            return 1

    print("题目数: %d  题库已有: %d 条" % (len(qs), bank_size()))

    # 从外部答案文件读取（AI 预答）
    ans_file = args.answers or os.path.join(HERE, "answers.json")
    preset = {}
    if os.path.exists(ans_file):
        try:
            raw_preset = json.load(open(ans_file, encoding="utf-8"))
            if not isinstance(raw_preset, dict):
                print("⚠️ 答案文件必须是 {题干: 答案} 的 JSON 对象，已忽略: %s" % ans_file)
                raw_preset = {}
        except Exception as e:
            print("⚠️ 答案文件不是合法 JSON，已忽略: %s（%s）"
                  % (ans_file, str(e)[:60]))
            raw_preset = {}
        # 两套 key 都放进去：原文 + 归一化
        for k, v in raw_preset.items():
            preset[k] = v
            preset[_norm(k)] = v
    print("预置答案文件: %s（%d 条）" % (ans_file, len(preset)))

    def resolve(q):
        stem = q["stem"]
        r = search_local(stem)
        if r:
            raw = r.get("raw") or {}
            # 题库里存了答案文本 -> 用文本重建，选项乱序也不会错
            if raw.get("texts"):
                return (list(raw["texts"]), "local-text", 100)
            if r.get("answer"):
                # 只有字母：可能对应的是另一次的选项顺序，标低置信度
                return (r["answer"], "local-letter", 70)
        if stem in preset:
            return (preset[stem], "ai", 95)
        nk = _norm(stem)
        if nk in preset:
            return (preset[nk], "ai", 95)
        # 宽松匹配：题干前 30 字相同也算
        if len(nk) >= 16:
            head = nk[:30]
            for pk, pv in preset.items():
                if len(pk) >= 16 and (pk[:30] == head):
                    return (pv, "ai~", 85)
        return None

    items, stats, unresolved = plan(
        qs, resolve,
        target_score=args.score,
        wrong_ratio=(args.wrong / 100.0 if args.wrong is not None else None),
        seed=args.seed,
        total_score=args.total_score)

    print()
    print("=== 作答计划 ===")
    for it in items:
        q = qs[it["index"]]
        opts = {o["choice"]: o["text"] for o in q["options"]}
        ans_txt = " / ".join(opts.get(x, x) for x in it["letters"])
        flag = " ❌故意错" if it["is_wrong"] else ""
        print("  %2d. [%s] %s -> %s%s  (%s)" % (
            it["index"] + 1, it["type"][:5], it["stem"][:26],
            ",".join(it["letters"]), flag, it["source"]))
        print("        选中: %s" % ans_txt[:70])

    print()
    print("已解出 %d / %d   未解出 %d   故意错 %d" % (
        stats["resolved"], stats["total"], stats["unresolved"],
        stats["wrong"]))
    if stats.get("full_score"):
        print("预估得分: %s / %s" % (stats["est_score"], stats["full_score"]))
    if stats["by_source"]:
        print("来源: %s" % stats["by_source"])
    if unresolved:
        print()
        print("=== 未解出的题（需补充答案）===")
        for u in unresolved:
            print("  第%d题: %s" % (u["index"] + 1, u["stem"][:60]))

    if args.out:
        json.dump({"items": items, "unresolved": unresolved,
                   "stats": stats}, open(args.out, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        print("\n计划已保存: %s" % args.out)
    return 0


_PROGRESS_FILE = ""


def _set_progress_file(path):
    global _PROGRESS_FILE
    _PROGRESS_FILE = path or ""


def _progress(stage, message, **extra):
    """把当前阶段原子写到进度文件，供 App 实时读取。"""
    path = _PROGRESS_FILE
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        data = {"stage": stage, "message": message, "ts": time.time()}
        data.update(extra)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def _params_from_answer_url(aq):
    q = {}
    for kv in (aq or "").split("&"):
        if "=" in kv:
            k, v = kv.split("=", 1)
            q[k] = v
    need = ["courseId", "classId", "workId", "workAnswerId", "enc"]
    return q if all(k in q for k in need) else None


def _fetch_question_at(s, params, index):
    p = dict(params)
    p["index"] = str(index)
    r = s.get(API_BASE + "/work/phone/doHomeWork", params=p,
              headers=HDRS, allow_redirects=True, timeout=30)
    return parse_question(r.text)


def _commit_only(args):
    """答案已经保存过：只读最后一页最新字段并提交，不重新保存。"""
    _progress("loading", "正在准备交卷…")
    plan_file = args.plan or os.path.join(DATA_DIR, "plan.json")
    try:
        items = json.load(open(plan_file, encoding="utf-8")).get("items") or []
    except Exception as e:
        _progress("failed", "读取计划失败: %s" % str(e)[:120])
        return 3
    if not items:
        _progress("failed", "作答计划为空")
        return 3

    params = None
    cache_file = getattr(args, "paper_cache", "") or ""
    if cache_file and os.path.exists(cache_file):
        try:
            cp = json.load(open(cache_file, encoding="utf-8")).get("params") or {}
            if str(cp.get("workId") or "") == str(args.work_id) and cp.get("workAnswerId"):
                params = cp
        except Exception:
            params = None
    s = get_sess()
    if not params:
        _progress("loading", "正在读取确认页…")
        uid = args.user_id
        if not uid:
            for c in s.cookies:
                if c.name in ("_uid", "UID"):
                    uid = c.value
                    break
        aq, aerr = get_answer_url(
            s, args.course_id, args.class_id, args.work_id, args.enc_task, uid)
        if aerr or not aq:
            _progress("failed", "无法读取确认页: %s" % (aerr or "缺少参数"))
            return 3
        params = _params_from_answer_url(aq)
        if not params:
            _progress("failed", "确认页参数不完整，请先点保存答案")
            return 3

    first = _fetch_question_at(s, params, 0)
    total = first.get("total")
    if not total:
        _progress("failed", "无法确定总题数，请先点保存答案后再交卷")
        return 3
    last = _fetch_question_at(s, params, total - 1)
    if not last.get("qid") or not last.get("fields"):
        _progress("failed", "最后一页读取失败，请先点保存答案后再交卷")
        return 3

    item = None
    for it in items:
        if str(it.get("qid") or "") == str(last.get("qid")):
            item = it
            break
    if item is None:
        # 按页号兜底
        for it in items:
            if int(it.get("index", -1)) == int(last.get("index", -2)):
                item = it
                break
    if item is None:
        _progress("failed", "交卷答案与当前最后一页不匹配，请重新保存答案")
        return 3

    ans_texts = [str(x).strip() for x in (item.get("texts") or []) if str(x).strip()]
    if ans_texts:
        def _nt(x):
            x = str(x)
            x = re.sub(r'^\s*[A-Z][.、．:：]\s*', '', x)
            return re.sub(r'\s+', '', x)
        wanted = {_nt(x) for x in ans_texts}
        matched = [o["choice"] for o in (last.get("options") or [])
                   if _nt(o.get("text")) in wanted]
        if not matched:
            _progress("failed", "最后一页答案文本无法匹配当前选项")
            return 3
        if not last.get("multi") and len(matched) > 1:
            matched = matched[:1]
        val = "".join(sorted(set(matched)))
    else:
        val = "".join(sorted(item.get("letters") or []))
    if not val:
        _progress("failed", "最后一页没有可提交的答案")
        return 3

    _progress("committing", "正在交卷…")
    ans_map = {}
    for it in items:
        qid = it.get("qid")
        if qid and str(qid) != str(last.get("qid")):
            ans_map[str(qid)] = (it.get("texts") or []) if (it.get("texts") and not it.get("letters")) else "".join(sorted(it.get("letters") or []))
    ans_map[str(last.get("qid"))] = val
    cok, cresp = commit_work(
        s, [last], params, enc_task=args.enc_task,
        user_id=args.user_id, answers=ans_map)
    if cok:
        print("✅ 交卷成功（已核验 answer URL status=1）")
        _progress("done", "已交卷")
        return 0
    fmsg = str(cresp.get("msg") if isinstance(cresp, dict) else cresp)
    _progress("failed", fmsg[:200])
    print("❌ 交卷失败: %s" % fmsg[:200])
    return 3


def cmd_apply(args):
    _set_progress_file(getattr(args, "progress_file", "") or "")
    if getattr(args, "commit_only", False):
        return _commit_only(args)
    _progress("loading", "正在准备保存…")
    params = qs = None
    cache_file = getattr(args, "paper_cache", "") or ""
    if cache_file and os.path.exists(cache_file):
        try:
            cached = json.load(open(cache_file, encoding="utf-8"))
            cp = cached.get("params") or {}
            if str(cp.get("workId") or "") == str(args.work_id) and cp.get("workAnswerId"):
                params = cp
                s = get_sess()
                # 选项顺序可能每次进入都重排：只复用确认页参数，
                # 当前题目/选项顺序必须重新读，保存时按答案文本匹配。
                _progress("loading", "正在读取当前题目顺序…")
                qs, _total, _trunc = fetch_all(s, params)
        except Exception:
            params = qs = None
    if params and qs:
        err = None
    else:
        _progress("loading", "正在读取作业和确认页…")
        s, params, qs, err = _load(args)
    if err:
        _progress("failed", err)
        print("❌ %s" % err)
        return 1
    if not qs:
        print("❌ 这份作业当前没有可作答的题目（可能已交卷或已过时效）")
        return 1
    if any(q.get("review_only") for q in qs):
        print("❌ 该历史作业已过时效，只能查看题目，不能保存或交卷")
        print("   用 paper / prompt 可查看题目；如需作答请让老师重新开放。")
        return 1
    plan_file = args.plan or os.path.join(DATA_DIR, "plan.json")
    if not os.path.exists(plan_file):
        print("❌ 没有作答计划: %s（先跑 solve）" % plan_file)
        return 1
    try:
        d = json.load(open(plan_file, encoding="utf-8"))
    except Exception as e:
        print("❌ 计划文件不是合法 JSON: %s（%s）" % (plan_file, str(e)[:80]))
        return 1
    items = d.get("items") or []
    if not items:
        print("❌ 计划为空")
        return 1
    # ★ 计划必须覆盖全部题目：少题说明 solve/prompt 漏题（常见于页面混有
    #   不支持的题型），继续写会变成残缺答案/残缺卷，必须中止。
    qids = {str(q.get("qid")) for q in qs if q.get("qid")}
    pids = {str(it.get("qid")) for it in items if it.get("qid")}
    missing = sorted(qids - pids)
    if missing:
        print("❌ 计划缺少 %d 题（qid: %s），已中止，避免保存/交残缺卷。"
              % (len(missing), ", ".join(missing)[:120]))
        print("   请重新 solve 生成覆盖全部题目的计划；"
              "若页面含不支持的题型，先解决支持问题。")
        return 1
    print("题目 %d，计划 %d 条" % (len(qs), len(items)))
    _progress("saving", "正在保存答案…")
    mode = "正式交卷" if args.commit else "只保存（不交卷）"
    print("模式: %s" % mode)
    if args.commit and not args.yes:
        print("⚠️ 正式交卷不可撤销。确认请加 --yes")
        return 1

    # 检查作业是否已经提交：answer URL 里的 status=1 就是「已交卷」标志。
    # 已经交卷后再保存，服务端会逐题回「作业已完成，无法提交」——
    # 那会白跑 25 次请求，所以先拦下来。
    try:
        uid = args.user_id
        if not uid:
            for c in s.cookies:
                if c.name in ("_uid", "UID"):
                    uid = c.value
                    break
        aq, aerr = get_answer_url(
            s, args.course_id, args.class_id, args.work_id,
            args.enc_task, uid)
        st = (parse_qs(aq or "").get("status") or [""])[0]
        if st == "1":
            print()
            print("❌ 这份作业已经交卷（answer URL 带 status=1），无法再保存答案。")
            print("   要重新作答请先申请重做：")
            print("     python3 cx.py redo %s %s --class-id %s --yes"
                  % (args.course_id, args.work_id, args.class_id))
            return 1
    except Exception:
        pass

    # 只交卷：答案已经保存过，不再逐题 tempSave，直接取最后一页最新字段提交。
    if getattr(args, "commit_only", False):
        _progress("committing", "正在交卷…")
        ans_map = {}
        for it in items:
            qid = it.get("qid")
            if qid:
                ans_map[str(qid)] = (it.get("texts") or []) if (it.get("texts") and not it.get("letters")) else "".join(sorted(it.get("letters") or []))
        cok, cresp = commit_work(
            s, qs, params, enc_task=args.enc_task,
            user_id=args.user_id, answers=ans_map)
        if cok:
            print("✅ 交卷成功（已核验 answer URL status=1）")
            print("   服务端返回: %s" % str(cresp)[:120])
            _progress("done", "已交卷")
            return 0
        fmsg = str(cresp.get("msg") if isinstance(cresp, dict) else cresp)
        _progress("failed", fmsg[:200])
        print("❌ 交卷失败: %s" % fmsg[:200])
        return 3

    # 主观题：改用电脑版整卷表单保存，绕开手机端逐题翻页游标问题
    _subjective = any((q.get("subjective") or (q.get("blanks") and not q.get("options")))
                      for q in qs)
    if _subjective:
        ans_map = {}
        for it in items:
            qid = str(it.get("qid") or "")
            if not qid:
                continue
            texts = [str(x).strip() for x in (it.get("texts") or []) if str(x).strip()]
            if texts:
                ans_map[qid] = texts
        print()
        print("整卷保存（电脑版表单，一次提交 %d 题）…" % len(ans_map))
        _commit_only = bool(getattr(args, "commit_only", False))
        resp = save_paper_desktop(s, args.course_id, args.class_id,
                                  args.work_id, ans_map,
                                  submit=False) if not _commit_only else {"status": True}
        okd = bool(resp.get("status"))
        print("保存返回: %s" % str(resp)[:160])
        _progress("saved" if okd else "failed",
                  "答案已保存" if okd else "保存失败")
        if not okd:
            print("❌ 整卷保存失败")
            return 1
        # 回读校验：随意抽最后一题确认非空
        try:
            chk = work_detail(s, args.course_id, args.class_id, args.work_id,
                              get_cpi(s, args.course_id, class_id=args.class_id))
            _, cf, cq = parse_desktop_form((chk or {}).get("html") or "")
            filled = sum(1 for q in cq
                         if ((cf.get("answer%s" % q) or "").strip()
                             or (cf.get("answerEditor%s1" % q) or "").strip()))
            print("回读校验：%d/%d 题有答案" % (filled, len(cq)))
            if filled < len(ans_map):
                print("❌ 回读校验未通过，暂不交卷")
                return 2
        except Exception as e:
            print("回读校验异常（忽略）: %s" % str(e)[:60])
        if args.commit:
            print()
            print("正在提交（整卷表单）…")
            resp2 = save_paper_desktop(s, args.course_id, args.class_id,
                                       args.work_id, ans_map, submit=True)
            print("提交返回: %s" % str(resp2)[:160])
            if resp2.get("status"):
                print("✅ 提交成功")
                _progress("done", "已提交")
                return 0
            print("❌ 提交失败")
            return 3
        return 0

    done = [0]

    def prog(i, n, it, ok):
        done[0] += 1
        if done[0] % 5 == 0 or done[0] == len(items):
            print("  进度 %d/%d" % (done[0], len(items)))

    ok, fail = apply_plan(s, qs, items, params,
                                   temp_save=True,
                                   sleep=args.sleep, progress=prog,
                                   workers=getattr(args, 'workers', 1))
    print()
    print("保存成功 %d / 失败 %d" % (ok, len(fail)))
    if args.commit:
        _progress("saved", "答案已保存，准备交卷…")
    else:
        _progress("done", "答案已保存（未交卷）")
    for f in fail:
        print("  第%d题失败: %s" % (f["index"] + 1, f["msg"]))
    # 回写题库的数量 = 实际保存成功且不是故意错的题
    n_wrong = sum(1 for it in items if it.get("is_wrong"))
    fail_idx = {f.get("index") for f in fail}
    learned = sum(1 for it in items
                  if not it.get("is_wrong") and it.get("index") not in fail_idx)
    if learned:
        print("题库: 已回写 %d 条作答（含选项文本）" % learned)
    if n_wrong:
        print("       %d 条故意答错的未入库" % n_wrong)

    # 交卷：只发一次请求。
    # 逐题发 tempSave=false 时服务端收到第一题就交卷了，后面全是「作业已完成」，
    # 白打 24 个请求还会报到一堆假失败。
    if args.commit:
        if fail:
            print()
            print("⚠️ 有 %d 题保存失败，为免交上去是残缺卷，暂不交卷。" % len(fail))
            print("   修正后重跑 apply（不必加 --commit）再交卷。")
            return 2
        print()
        print("正在交卷…")
        _progress("committing", "正在交卷…")
        # 构造 {qid: 'ABC'} 答案表，供 commit_work 拼"当前页完整表单"。
        ans_map = {}
        for it in items:
            qid = it.get("qid")
            if qid:
                ans_map[str(qid)] = (it.get("texts") or []) if (it.get("texts") and not it.get("letters")) else "".join(sorted(it.get("letters") or []))
        cok, cresp = commit_work(
            s, qs, params, enc_task=args.enc_task,
            user_id=args.user_id, answers=ans_map)
        if cok:
            print("✅ 交卷成功（已核验 answer URL status=1）")
            print("   服务端返回: %s" % str(cresp)[:120])
            _progress("done", "已交卷")
        else:
            fail_msg = str(cresp.get("msg")
                           if isinstance(cresp, dict) else cresp)
            print("❌ 交卷失败: %s" % fail_msg[:200])
            print("   服务端返回: %s" % str(cresp.get("server")
                                        if isinstance(cresp, dict) else "")[:160])
            if args.auto_fix and ("合格线" in fail_msg or "需要重做" in fail_msg):
                print()
                print("成绩未达到合格线，正在自动读取平台答案并重新交卷，请稍等…")
                _progress("not_full", "本次未满分，正在读取平台答案回填…")
                fix_items, missing, fwarn = review_fix_items(
                    s, qs, params, enc_task=args.enc_task,
                    user_id=args.user_id)
                if not fix_items:
                    _progress("failed", "自动修正中止：%s" % "；".join(missing)[:200])
                    print("❌ 自动修正中止: %s" % "；".join(missing)[:200])
                    if fwarn:
                        print("   提示: %s" % fwarn[:160])
                    return 3
                ok2, fail2 = apply_plan(s, qs, fix_items, params,
                                        temp_save=True, sleep=args.sleep,
                                        workers=getattr(args, 'workers', 1))
                print("自动填入并保存: 成功 %d / 失败 %d" % (ok2, len(fail2)))
                _progress("fixing", "标准答案已填入，正在重新交卷…")
                if fail2:
                    print("❌ 自动修正后仍有保存失败，未交卷")
                    return 3
                ans2 = {}
                for it in fix_items:
                    qid = it.get("qid")
                    if qid:
                        ans2[str(qid)] = "".join(sorted(it.get("letters") or []))
                cok2, cresp2 = commit_work(
                    s, qs, params, enc_task=args.enc_task,
                    user_id=args.user_id, answers=ans2)
                if cok2:
                    print("✅ 自动修正后交卷成功（已核验 answer URL status=1）")
                    print("   服务端返回: %s" % str(cresp2)[:120])
                    _progress("done", "已交卷（自动修正后）")
                    return 0
                _progress("failed", "自动修正后交卷仍失败")
                print("❌ 自动修正后交卷仍失败: %s"
                      % str(cresp2.get("msg") if isinstance(cresp2, dict)
                            else cresp2)[:200])
                return 3
            print("   提示: 若平台仍显示「待重做」，说明没交成，"
                  "可重跑本命令；答案已保存，不会丢。")
            print("   如需自动读取批阅页答案并重交，加 --auto-fix。")
            return 3
    return 0 if not fail else 2


def cmd_banksize(args):
    print("本地题库: %d 条" % bank_size())
    bank = load_bank()
    for i, (k, v) in enumerate(list(bank.items())[:10]):
        print("  %d. %s -> %s (%s)" % (i + 1, v.get("stem", k)[:40],
                                      v.get("answer"), v.get("source")))
    return 0


def _discussion_course(s, course=""):
    cs = list_courses(s)
    course = (course or "").strip()
    if course:
        for c in cs:
            if str(c.get("courseId")) == course:
                return c
        for c in cs:
            if course in (c.get("name") or ""):
                return c
    if len(cs) == 1:
        return cs[0]
    raise RuntimeError("没找到课程：%s" % (course or "（请指定课程名或 courseId）"))


def _discussion_links(s, c):
    """从课程主页提取讨论页所需的 enc/openc/showChooseClazzId。"""
    cid, clz, cpi = c["courseId"], c["clazzId"], c.get("cpi") or ""
    url = ("https://mooc1.chaoxing.com/mooc-ans/visit/stucoursemiddle"
           "?courseid=%s&clazzid=%s&cpi=%s&v=1" % (cid, clz, cpi))
    r = robust(s, "get", url, allow_redirects=True)
    html = r.text
    m = re.search(r'href="([^"]*/bbscircle/grouptopic[^"]+)"', html)
    enc = openc = ""
    if m:
        href = m.group(1)
        q = {}
        for part in href.split("?", 1)[-1].split("&"):
            if "=" in part:
                k, v = part.split("=", 1)
                q[k] = v
        enc = q.get("enc", "")
        openc = q.get("openc", "")
        show = q.get("showChooseClazzId", "")
    else:
        show = clz
    return {"courseId": cid, "clazzId": clz, "cpi": cpi,
            "enc": enc, "openc": openc, "showChooseClazzId": show or clz,
            "referer": r.url}


def _parse_discussion_topics(html):
    out = []
    parts = re.split(r'<div class="content1118" id="topic_(\d+)"', html)
    for i in range(1, len(parts), 2):
        tid, block = parts[i], parts[i + 1]
        name = re.search(r'<span class="name">(.*?)</span>', block, re.S)
        date = re.search(r'<span class="danwei">(.*?)</span>', block, re.S)
        title = re.search(r'<h3[^>]*class="bt[^"]*"[^>]*>(.*?)</h3>', block, re.S)
        body = re.search(r'<p class="stuFont">(.*?)</p>', block, re.S)
        detail = re.search(r"openDetail\('([^']*gettopicdetail[^']*)'\)", block)
        clean = lambda x: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", x or "")).strip()
        title_text = clean(title.group(1)) if title else ""
        content_text = clean(body.group(1)) if body else ""
        # 教师提问型讨论：题干写在 <h3 class="bt"> 里，正文容器是空的，
        # 这时把标题当正文，否则 App 拿到的题干是空字符串。
        if not content_text:
            content_text = title_text
        out.append({
            "topicId": tid,
            "author": clean(name.group(1)) if name else "",
            "date": clean(date.group(1)) if date else "",
            "title": title_text,
            "content": content_text,
            "detailPath": detail.group(1) if detail else "",
        })
    return out


def list_discussions(s, course="", teacher="", max_pages=3):
    c = _discussion_course(s, course)
    links = _discussion_links(s, c)
    url = "https://mooc1.chaoxing.com/mooc-ans/bbscircle/grouptopic"
    out = []
    seen = set()
    last_value = ""
    for page in range(1, max_pages + 1):
        data = {
            "courseId": links["courseId"], "clazzid": links["clazzId"],
            "page": page, "topicPage": page, "folderId": "",
            "showChooseClazzId": links["showChooseClazzId"],
            "lastGetTopicListTime": "", "ut": "s", "lastValue": last_value,
            "cpi": links["cpi"], "openc": links["openc"], "enc": links["enc"],
        }
        r = s.post(url, data=data, timeout=30,
                   headers={"X-Requested-With": "XMLHttpRequest",
                            "Referer": links["referer"]})
        if r.status_code != 200:
            break
        rows = _parse_discussion_topics(r.text)
        fresh = [x for x in rows if x["topicId"] not in seen]
        if not fresh:
            break
        for x in fresh:
            seen.add(x["topicId"])
            out.append(x)
        last_value = str(int(time.time() * 1000))
    if teacher:
        out = [x for x in out if teacher in (x.get("author") or "")]
    return {"ok": True, "course": c, "teacher": teacher,
            "topics": out, "total": len(out)}


def discussion_detail(s, course, topic_id, me=""):
    c = _discussion_course(s, course)
    links = _discussion_links(s, c)
    lst = list_discussions(s, course, teacher="", max_pages=3)
    one = None
    for x in lst.get("topics") or []:
        if str(x.get("topicId")) == str(topic_id):
            one = x
            break
    if not one:
        raise RuntimeError("没找到讨论话题：%s" % topic_id)
    path = one.get("detailPath") or ""
    if not path:
        raise RuntimeError("讨论话题缺少详情地址")
    url = "https://mooc1.chaoxing.com" + path
    r = robust(s, "get", url, allow_redirects=True)
    html = r.text
    # topicContent 是 <p>，不是 <div>；教师提问型讨论里它是空的，正文在 h3.bt 里。
    body = re.search(r'<p[^>]*id="topicContent"[^>]*>(.*?)</p>', html, re.S)
    title = re.search(r'<h3 class="bt ol"[^>]*>(.*?)</h3>', html, re.S)
    clean = lambda x: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", x or "")).strip()
    title_text = clean(title.group(1)) if title else (one.get("title") or "")
    body_text = clean(body.group(1)) if body else ""
    replies = []
    blocks = re.split(r'<div class="SecondDiv[^"]*"[^>]*id="plDiv_(\d+)"', html)
    for i in range(1, len(blocks), 2):
        rb = blocks[i + 1]
        name = re.search(r'<span class="name">(.*?)</span>', rb, re.S)
        txt = re.search(r'<h3[^>]*id="replyfirstname_[^"]*"[^>]*>(.*?)</h3>', rb, re.S)
        date = re.search(r'<p class="gray">(.*?)</p>', rb, re.S)
        replies.append({"replyId": blocks[i], "author": clean(name.group(1)) if name else "",
                        "content": clean(txt.group(1)) if txt else "",
                        "date": clean(date.group(1)) if date else ""})
    if not me:
        me = fetch_realname(s)
    is_user = bool(me) and any((x.get("author") or "").strip() == me for x in replies)
    # 正文优先：列表里抓到的正文 → 详情页 topicContent → 标题（教师提问型讨论正文为空）。
    content = (one.get("content") or "").strip()
    if not content or content.isdigit():
        content = body_text or title_text
    return {"ok": True, "course": c, "topicId": str(topic_id),
            "title": title_text,
            "content": content,
            "author": one.get("author", ""), "replies": replies,
            "isUserReplied": is_user, "myName": me, "detailUrl": r.url}


def discussion_status(s, course, detail_path, me=""):
    """只查一个话题详情里的回复作者，判断当前账号是否已回复（比重复拉列表快）。"""
    if detail_path.startswith("http"):
        url = detail_path
    else:
        url = "https://mooc1.chaoxing.com" + detail_path
    r = robust(s, "get", url, allow_redirects=True)
    html = r.text or ""
    if not me:
        me = fetch_realname(s)
    if not me:
        return False
    blocks = re.split(r'<div class="SecondDiv[^"]*"[^>]*id="plDiv_(\d+)"', html)
    for i in range(1, len(blocks), 2):
        name = re.search(r'<span class="name">(.*?)</span>', blocks[i + 1], re.S)
        if name and re.sub(r'<[^>]+>', '', name.group(1)).strip() == me:
            return True
    return False


def reply_discussion(s, course, topic_id, content, dry=False, force=False):
    content = (content or "").strip()
    if not content:
        raise RuntimeError("回复内容为空")
    d = discussion_detail(s, course, topic_id)
    c = d["course"]
    links = _discussion_links(s, c)
    if d.get("isUserReplied") and not force:
        return {"ok": False, "blocked": True,
                "message": "该讨论话题你已经回复过，不能重复发送",
                "topicId": str(topic_id)}
    if dry:
        return {"ok": True, "dry": True, "message": "预览：将回复 %s" % topic_id,
                "content": content}
    url = "https://mooc1.chaoxing.com/mooc-ans/bbscircle/addreply"
    data = {
        "clazzid": links["clazzId"],
        "topicId": str(topic_id),
        "content": content,
        "files": "",
        "cpi": links["cpi"],
        "ut": "s",
        "attachmentFile": "",
        "openc": links["openc"],
        "showChooseClazzId": "list_%s" % links["clazzId"],
    }
    r = s.post(url, data=data, timeout=30,
               headers={"X-Requested-With": "XMLHttpRequest",
                        "Referer": d.get("detailUrl") or links["referer"]})
    text = (r.text or "").strip()
    ok = not text.lower().startswith("error")
    return {"ok": ok, "status": r.status_code,
            "message": text[:300] if text else ("回复成功" if ok else "回复失败"),
            "course": c, "topicId": str(topic_id)}


def cmd_discussions(args):
    s = ensure_session()
    data = list_discussions(s, args.course, args.teacher)
    print("%s — 讨论话题（%d 条）" % (data["course"].get("name"), data["total"]))
    print("-" * 100)
    print("%-14s %-18s %-10s %s" % ("topicId", "老师/作者", "日期", "标题 / 内容"))
    for x in data["topics"]:
        text = x.get("title") or x.get("content") or ""
        print("%-14s %-18s %-10s %s" % (x["topicId"], (x.get("author") or "")[:18],
                                        (x.get("date") or "")[:10], text[:60]))
    return 0


def cmd_discussion(args):
    s = ensure_session()
    d = discussion_detail(s, args.course, args.topic_id)
    print("课程: %s" % d["course"].get("name"))
    print("作者: %s  话题: %s" % (d.get("author"), d.get("title")))
    print("内容: %s" % (d.get("content") or "")[:1000])
    print("\n回复（%d 条）:" % len(d.get("replies") or []))
    for x in d.get("replies") or []:
        print("  %s: %s" % (x.get("author"), (x.get("content") or "")[:120]))
    return 0


def cmd_discussion_reply(args):
    s = ensure_session()
    d = reply_discussion(s, args.course, args.topic_id, args.content,
                         dry=args.dry, force=args.force)
    print(("✅ " if d.get("ok") else "❌ ") + str(d.get("message")))
    return 0 if d.get("ok") else 1


def main():
    # login 是独立子系统，参数自己解析，这里先拦截
    if len(sys.argv) > 1 and sys.argv[1] == "login":
        try:
            return login_main(sys.argv[2:])
        except KeyboardInterrupt:
            print("\n已取消")
            return 130
        except Exception as e:
            print("❌ 运行出错: %s: %s" % (type(e).__name__, str(e)[:200]))
            return 1

    ap = argparse.ArgumentParser(description="学习通作业工具")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("list", help="课程与待办作业")
    p.set_defaults(func=cmd_list)
    p = sub.add_parser("inbox", help="历史作业总览（分数/状态/重做次数）")
    p.add_argument("--course-id", default="")
    p.add_argument("--no-detail", action="store_true",
                   help="不逐个查详情，只列列表页信息（更快）")
    p.add_argument("--scores", action="store_true",
                   help="逐份去批阅页累加真实分数（慢，每份多一次请求）")
    p.add_argument("--work-answer-id", default="",
                   help="配合 --scores：详情页取不到 answerId 时用它")
    p.add_argument("--out", default="")
    p.set_defaults(func=cmd_inbox)

    p = sub.add_parser("banksize", help="本地题库统计")
    p.set_defaults(func=cmd_banksize)

    for nm, fn in (("status", cmd_status), ("redo", cmd_redo)):
        p = sub.add_parser(nm)
        p.add_argument("course_id")
        p.add_argument("work_id")
        p.add_argument("enc_task", nargs="?", default="")
        p.add_argument("--class-id", required=True)
        p.add_argument("--user-id", default="")
        p.add_argument("--cpi", default="", help="班级 cpi，不给会自动查")
        p.add_argument("--work-answer-id", default="")
        p.add_argument("--yes", action="store_true")
        p.set_defaults(func=fn)

    p = sub.add_parser("plan", help="生成作答计划（自动处理选项乱序）")
    p.add_argument("course_id")
    p.add_argument("work_id")
    p.add_argument("enc_task", nargs="?", default="")
    p.add_argument("--class-id", required=True)
    p.add_argument("--work-answer-id", default="", help="不给则只用本地题库")
    p.add_argument("--user-id", default="")
    p.add_argument("--times", type=int, default=None)
    p.add_argument("--out", default="")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("prompt", help="导出题目给 agent/AI 作答")
    p.add_argument("course_id")
    p.add_argument("work_id")
    p.add_argument("enc_task", nargs="?", default="")
    p.add_argument("--class-id", required=True)
    p.add_argument("--user-id", default="")
    p.add_argument("--out", default="")
    p.set_defaults(func=cmd_prompt)

    p = sub.add_parser("std", help="读取标准答案（需已提交）")
    p.add_argument("course_id")
    p.add_argument("work_id")
    p.add_argument("enc_task", nargs="?", default="")
    p.add_argument("--class-id", required=True)
    p.add_argument("--cpi", default="", help="班级 cpi，不给会自动查")
    p.add_argument("--work-answer-id", default="", help="不给会自动从详情页取")
    p.add_argument("--times", type=int, default=None,
                   help="第几次记录，默认自动取最新")
    p.add_argument("--user-id", default="")
    p.add_argument("--out", default="")
    p.set_defaults(func=cmd_std)

    for name, fn in (("paper", cmd_paper), ("solve", cmd_solve),
                     ("apply", cmd_apply)):
        p = sub.add_parser(name)
        p.add_argument("course_id")
        p.add_argument("work_id")
        p.add_argument("enc_task", nargs="?", default="")
        p.add_argument("--class-id", required=True)
        p.add_argument("--user-id", default="")
        p.add_argument("--out", default="")
        p.add_argument("--answers", default="")
        p.add_argument("--plan", default="")
        p.add_argument("--score", type=float, default=None)
        p.add_argument("--total-score", type=float, default=100.0)
        p.add_argument("--wrong", type=float, default=None,
                       help="错题百分比（3 = 3%%）")
        p.add_argument("--seed", type=int, default=None)
        p.add_argument("--sleep", type=float, default=0.15)
        p.add_argument("--workers", type=int, default=1,
                       help="并发保存线程数，默认 1；App 使用 2")
        p.add_argument("--commit", action="store_true")
        p.add_argument("--yes", action="store_true")
        p.set_defaults(func=fn)

    # apply 专用：交卷未达到合格线时，自动读取批阅页正确答案、填入并重交一次。
    p.add_argument("--auto-fix", action="store_true",
                   help="交卷未达到合格线时自动读取批阅页答案并重交")
    p.add_argument("--progress-file", default="",
                   help="把当前阶段写入 JSON 进度文件，供 App 实时显示")
    p.add_argument("--paper-cache", default="",
                   help="复用刚读取的 params/qs，跳过确认页和逐页取题")
    p.add_argument("--commit-only", action="store_true",
                   help="答案已保存，只提交最后一页并核验，不重新逐题保存")

    p = sub.add_parser("paper-name", help="按中文课程名/作业名读取题目")
    p.add_argument("course_name")
    p.add_argument("work_title", nargs="?", default="")
    p.add_argument("--pick", type=int, default=None,
                   help="直接选择列表中的序号（非交互环境用）")
    p.add_argument("--user-id", default="")
    p.add_argument("--out", default="")
    p.set_defaults(func=cmd_paper_name)

    p = sub.add_parser("discussions", help="学习通课程讨论话题")
    p.add_argument("course", nargs="?", default="")
    p.add_argument("--teacher", default="", help="只看某个老师/作者的话题")
    p.set_defaults(func=cmd_discussions)

    p = sub.add_parser("discussion", help="学习通讨论话题详情")
    p.add_argument("course")
    p.add_argument("topic_id")
    p.set_defaults(func=cmd_discussion)

    p = sub.add_parser("discussion-reply", help="回复学习通讨论话题")
    p.add_argument("course")
    p.add_argument("topic_id")
    p.add_argument("--content", required=True)
    p.add_argument("--dry", action="store_true")
    p.add_argument("--force", action="store_true", help="已回复时仍强制再发一条")
    p.set_defaults(func=cmd_discussion_reply)

    args = ap.parse_args()
    if not args.cmd:
        ap.print_help()
        return 1
    try:
        return args.func(args) or 0
    except KeyboardInterrupt:
        print("\n已取消")
        return 130
    except Exception as e:
        # 网络抖动 / 页面改版时给一句人话，而不是整段 traceback
        print("❌ 运行出错: %s: %s" % (type(e).__name__, str(e)[:200]))
        return 1


# ====================================================================
# 来自 login.py —— 登录/Cookie
# ====================================================================

"""学习通登录 / Cookie 获取工具

两种模式：
  via       Android：从 Via 浏览器数据库读 cookie（需 root）
  browser   电脑：拉起浏览器让用户登录，用 CDP 读 cookie
  import    手动粘贴 Cookie 字符串导入
  check     检查当前 cookie 是否有效

用法：
  python3 py via
  python3 py browser
  python3 py import --file ck.txt
  python3 py check
  python3 py whoami
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time


TMP_DIR = os.path.join(DATA_DIR, "tmp")

# 多账号归档目录：cookies/accounts/<uid>.json
ACCOUNT_DIR = os.path.join(COOKIE_DIR, "accounts")
ACCOUNT_INDEX = os.path.join(ACCOUNT_DIR, "index.json")

# Via 浏览器 Cookie 数据库（Android）
VIA_DB = "/data/data/mark.via/app_webview/Default/Cookies"
# data/tmp/via_ck.db 这份副本超过这么多分钟没更新，就提示「可能是旧账号」。
# 背景：Ubuntu 终端是 proot 环境，看不到 /data/data，读不到源库 mtime，
# 只能按副本自身年龄判断。10 分钟足够覆盖「刚登录完就跑」的正常场景。
COPY_STALE_MIN = 10

# 学习通登录页
LOGIN_URL = "https://passport2.chaoxing.com/login?fid=&newversion=true&refer=https%3A%2F%2Fi.chaoxing.com"

UA_ANDROID = ("Mozilla/5.0 (Linux; Android 17; 2210132C Build/CP2A.260605.016; wv) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 "
      "Chrome/153.0.8010.57 Mobile Safari/537.36")

# 判断登录态的关键 cookie（至少要有其中一个）
KEY_COOKIES = ["xxtenc", "_uid", "vc3", "uf", "p_auth_token"]


# ---------------------------------------------------------------- 工具函数

def _load_jar():
    if not os.path.exists(COOKIE_FILE):
        return {}
    try:
        return json.load(open(COOKIE_FILE, encoding="utf-8"))
    except Exception:
        return {}
def _save_jar(jar):
    json.dump(jar, open(COOKIE_FILE, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


def _relpath(p):
    """项目内相对路径；Windows 跨盘符时 relpath 会抛 ValueError，退回绝对路径。"""
    try:
        return os.path.relpath(p, HERE)
    except Exception:
        return p


def backup_cookie_file():
    """覆盖 cookies.json 前先备份一份（带时间戳），返回备份路径或空串。"""
    if not os.path.exists(COOKIE_FILE):
        return ""
    bak = COOKIE_FILE + ".bak." + time.strftime("%Y%m%d%H%M%S")
    try:
        shutil.copy2(COOKIE_FILE, bak)
        return bak
    except Exception:
        return ""


# ---------------------------------------------------------------- 多账号归档

def fetch_realname(s=None, jar=None, timeout=20):
    """取当前账号的真实姓名。

    来源：i.chaoxing.com/base 里的
        <h3 aria-label="账号：张三" tabindex="0">张三</h3>
    aria-label 里是「账号：姓名」，直接取冒号后面的部分最稳。

    注意：这个页面**必须用 PC 的 UA_ANDROID**。
    用 Android 的 UA_ANDROID 去请求，服务端返回的是精简移动版
    （14KB，没有用户信息区）；换成 Windows/Chrome 的 UA_DESKTOP 才给完整版（84KB）。
    这就是早期「明明浏览器里能看到姓名、脚本却取不到」的原因。

    取不到返回 ""。调用方要能区分「取不到」和「这个人没名字」。
    """
    pc_ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/126 Safari/537.36")
    try:
        if s is None:
            s = _make_session(jar)
        r = s.get("https://i.chaoxing.com/base", timeout=timeout,
                  allow_redirects=True, headers={"User-Agent": pc_ua})
        t = r.text or ""
        # 首选 aria-label="账号：xxx"
        m = re.search(r'aria-label="账号[：:]\s*([^"]{1,32})"', t)
        if m:
            nm = m.group(1).strip()
            if nm and "登录" not in nm:
                return nm
        # 兜底：<li class="user"> 里的 <h3>姓名</h3>
        m = re.search(
            r'<li\s+class="user">(?:(?!</li>).){0,600}?'
            r'<h3[^>]*>([^<]{1,32})</h3>', t, re.S)
        if m:
            nm = m.group(1).strip()
            if nm and "登录" not in nm:
                return nm
    except Exception:
        pass
    return ""


def probe_account(jar=None, timeout=20):
    """探测一份 cookie 的可用性，返回 (状态字典)。

    分两层看，因为两者会不一致：
      - api  ：mooc1-api 业务接口还能不能用（刷课/作业靠它）
      - portal：i.chaoxing.com 门户是否还认这个登录态（取姓名靠它）
    实测见过「api 通、portal 掉线」的号，此时不能只报「已登录」。
    """
    out = {"api": False, "portal": False, "msg": "", "realname": ""}
    try:
        ok, msg = check_login(jar)
        out["api"] = bool(ok)
        out["msg"] = msg
    except Exception as e:
        out["msg"] = str(e)[:60]
    try:
        pc_ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                 "(KHTML, like Gecko) Chrome/126 Safari/537.36")
        s = _make_session(jar)
        t = s.get("https://i.chaoxing.com/base", timeout=timeout,
                  headers={"User-Agent": pc_ua}).text or ""
        if re.search(r'aria-label="账号[：:]', t) or 'class="user"' in t:
            out["portal"] = True
            m = re.search(r'aria-label="账号[：:]\s*([^"]{1,32})"', t)
            if m:
                out["realname"] = m.group(1).strip()
    except Exception:
        pass
    return out


def _flat(jar):
    """把 {域名: {name: value}} 展平成 {name: value}（后面的覆盖前面的）。"""
    out = {}
    for _dom, cks in (jar or {}).items():
        for k, v in cks.items():
            out[k] = v
    return out


def _uid_of(jar):
    f = _flat(jar)
    for k in ("_uid", "UID", "personId"):
        v = f.get(k)
        if v:
            return str(v)
    return ""


def _load_index():
    if not os.path.exists(ACCOUNT_INDEX):
        return {}
    try:
        return json.load(open(ACCOUNT_INDEX, encoding="utf-8"))
    except Exception:
        return {}


def _save_index(idx):
    os.makedirs(ACCOUNT_DIR, exist_ok=True)
    json.dump(idx, open(ACCOUNT_INDEX, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


def archive_account(jar, label="", realname=""):
    """把一份 cookie 归档到 accounts/<uid>.json，返回归档文件路径。

    同名（同 uid）覆盖，同时更新 index.json 里的姓名、标签与时间。
    这样每次拿到新 cookie 都不会丢掉旧账号。
    realname 为空时会尝试联网取一次姓名。
    """
    uid = _uid_of(jar) or "unknown"
    os.makedirs(ACCOUNT_DIR, exist_ok=True)
    path = os.path.join(ACCOUNT_DIR, "%s.json" % uid)
    json.dump(jar, open(path, "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    idx = _load_index()
    old = idx.get(uid) or {}
    nm = realname or old.get("realname", "")
    if not nm:
        nm = fetch_realname(jar=jar)
    idx[uid] = {
        "realname": nm,
        "label": label or old.get("label", ""),
        "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "domains": len(jar),
        "cookies": len(_flat(jar)),
        "file": os.path.basename(path),
    }
    _save_index(idx)
    return path


def save_and_archive(jar, label=""):
    """保存 cookies.json 并把旧号/新号都归档（多账号互不覆盖）。

    返回 (旧号归档文件名, 新号归档路径, 错误信息)。
    与 ``login via`` 的行为保持一致：browser / import 登录也应自动建档。
    """
    old_note = ""
    if os.path.exists(COOKIE_FILE):
        bak = backup_cookie_file()
        if bak:
            print("  旧 cookies.json 已备份: %s" % os.path.basename(bak))
        try:
            old = _load_jar()
            old_uid = _uid_of(old)
            new_uid = _uid_of(jar)
            if old_uid and old_uid != new_uid:
                p = archive_account(old)
                old_note = os.path.basename(p)
        except Exception:
            pass
    _save_jar(jar)
    try:
        p = archive_account(jar, label)
        return old_note, p, ""
    except Exception as e:
        return old_note, None, str(e)[:80]


def list_accounts():
    """列出所有已归档账号，按保存时间倒序。"""
    idx = _load_index()
    rows = []
    for uid, info in idx.items():
        path = os.path.join(ACCOUNT_DIR, info.get("file") or ("%s.json" % uid))
        rows.append({
            "uid": uid,
            "realname": info.get("realname", ""),
            "label": info.get("label", ""),
            "saved_at": info.get("saved_at", ""),
            "cookies": info.get("cookies", 0),
            "exists": os.path.exists(path),
            "path": path,
        })
    rows.sort(key=lambda r: r["saved_at"], reverse=True)
    return rows


def activate_account(key):
    """把归档的某个账号切换为当前 cookies.json。

    key 可以是 uid，也可以是标签（模糊匹配）。
    返回 (是否成功, 说明, uid)。
    """
    rows = list_accounts()
    hit = None
    for r in rows:
        if r["uid"] == str(key):
            hit = r
            break
    if hit is None:
        kw = str(key).lower()
        cands = [r for r in rows
                 if kw in (r.get("realname") or "").lower()
                 or kw in (r["label"] or "").lower() or kw in r["uid"]]
        if len(cands) == 1:
            hit = cands[0]
        elif len(cands) > 1:
            return False, "匹配到多个账号，请用 uid 指定：%s" % (
                ", ".join("%s(%s)" % (c["uid"], c.get("realname") or c["label"])
                          for c in cands)), ""
    if hit is None or not hit["exists"]:
        return False, "没有这个账号：%s（用 py accounts 查看全部）" % key, ""
    jar = json.load(open(hit["path"], encoding="utf-8"))
    # 切换前把当前 cookies.json 也归档，避免「手动改过 / 还没归档」的号被覆盖丢失
    try:
        old = _load_jar()
        if old and _uid_of(old) and _uid_of(old) != str(hit["uid"]):
            archive_account(old)
        backup_cookie_file()
    except Exception:
        pass
    _save_jar(jar)
    who = hit.get("realname") or hit["label"] or ""
    return True, "已切换到 %s %s" % (hit["uid"], who), hit["uid"]




def _make_session(jar=None):
    import requests
    s = requests.Session()
    s.trust_env = False
    s.headers.update({"User-Agent": UA_ANDROID})
    jar = jar if jar is not None else _load_jar()
    for dom, cookies in jar.items():
        for k, v in cookies.items():
            try:
                s.cookies.set(k, v, domain=dom)
            except Exception:
                pass
    return s


def _uid_from_session(s):
    """从 session 的 cookie 里拿 _uid / UID。"""
    for c in s.cookies:
        if c.name in ("_uid", "UID"):
            return c.value
    return ""


def check_login(jar=None):
    """返回 (是否登录, 说明)。

    注意：不要用 i.chaoxing.com/base 判断 —— 该地址即使是有效登录态
    也会 302 到 passport2.chaoxing.com/logout.html，会误判为失效。
    可靠做法是打业务 API：/mycourse/backclazzdata 返回 result=1 且有 channelList。
    """
    s = _make_session(jar)
    try:
        r = s.get(
            "https://mooc1-api.chaoxing.com/mycourse/backclazzdata?view=json&rss=1",
            timeout=25,
            allow_redirects=False,
        )
    except Exception as e:
        return False, "网络错误: %s" % str(e)[:60]

    if r.status_code in (301, 302, 303, 307, 308):
        loc = r.headers.get("Location", "")
        if "passport2" in loc or "login" in loc.lower():
            return False, "被跳转到登录页，cookie 已失效"
        return False, "被重定向(%s)，cookie 可能已失效" % r.status_code

    if r.status_code >= 500:
        return False, "平台暂时不可用（HTTP %s），不是 cookie 问题，请稍后重试" % r.status_code
    if "Service Temporarily Unavailable" in (r.text or ""):
        return False, "平台暂时不可用（服务端 503），不是 cookie 问题，请稍后重试"

    try:
        data = r.json()
    except Exception:
        body = r.text or ""
        if "<html" in body.lower():
            return False, "平台返回 HTML 页面（HTTP %s），不是 cookie 问题，请稍后重试" % r.status_code
        return False, "返回非 JSON（长度 %d），cookie 可能已失效" % len(body)

    if data.get("result") != 1:
        return False, "接口返回失败: %s" % str(data.get("msg"))[:60]

    chans = data.get("channelList") or []
    uid = _uid_from_session(s)
    return True, "已登录  uid=%s  课程通道=%d" % (uid or "?", len(chans))


def _jar_from_cookie_list(items):
    """[(domain, name, value)] -> {domain: {name: value}}"""
    jar = {}
    for dom, name, val in items:
        if not dom:
            dom = ".chaoxing.com"
        jar.setdefault(dom, {})[name] = val
    return jar


# ---------------------------------------------------------------- 安卓：Via

# 最近一次 via 读取的元信息，供 cmd_via 判断是否安全覆盖：
#   {"used_copy": bool, "copy_age_min": float,
#    "source_accessible": bool, "source_stale": bool}
LAST_VIA_META = {}


def via_cookies(db_path=VIA_DB):
    """从 Via 数据库读 chaoxing cookie。需要 root 复制数据库。

    ⚠️ 这里有一个很容易踩的坑（2026-10-22 实际踩过）：
    Ubuntu 终端环境没有 root，直接读不到 /data/data/mark.via 下的数据库，
    于是退化去读 data/tmp/via_ck.db 这个「副本」。如果这个副本是**上次**复制的，
    里面就是**上一个账号**的 cookie。

    症状：用户明明刚登录了新号，`login via` 读出来的还是旧号，
    而且不加 --force 时旧 cookies.json 还有效，会静默返回「未覆盖」，
    看起来一切正常，其实读到的是错的账号。必须重跑一次复制才正常。

    所以现在会检查副本新鲜度：
      - 副本不存在 → 提示如何复制
      - 副本存在但比源数据库旧（或源读不到、无法比较时给出警告）
        → 明确提示「可能读到旧账号」，并打印两个文件的时间
      - 读到 _uid 后，如果与当前 cookies.json 的 _uid 不同，额外提醒
    """
    import sqlite3
    global LAST_VIA_META
    meta = {"used_copy": False, "copy_age_min": 0.0,
            "source_accessible": False, "source_stale": False}
    LAST_VIA_META = meta

    os.makedirs(TMP_DIR, exist_ok=True)
    local = os.path.join(TMP_DIR, "via_ck.db")
    tmpd = tempfile.mkdtemp(prefix="via_")
    ok = False
    used_copy = False       # 是否退化为读副本

    # 1) 直接读（宿主有权限时）
    for src in (db_path, db_path + "-wal"):
        if os.path.exists(src):
            try:
                shutil.copy2(src, os.path.join(tmpd, os.path.basename(src)))
                ok = True
                meta["source_accessible"] = True
            except Exception as e:
                print("  ⚠️ 复制失败 %s: %s" % (src, str(e)[:60]))

    # 2) 退化：用已复制好的副本（data/tmp/via_ck.db）
    if not ok and os.path.exists(local):
        try:
            shutil.copy2(local, os.path.join(tmpd, "Cookies"))
            ok = True
            used_copy = True
            meta["used_copy"] = True
            print("  使用已复制的副本: %s" % local)
            # 副本新鲜度检查（两条判据）：
            # 1) 能 stat 源库：副本 mtime 早于源库 → 一定是旧副本（最可靠）
            # 2) proot 看不到源库：只能按副本自身年龄看（启发式）
            try:
                cp_mtime = os.path.getmtime(local)
                age = (time.time() - cp_mtime) / 60.0
                meta["copy_age_min"] = age
                print("  副本复制于 %s（%.0f 分钟前）" % (
                    time.strftime("%m-%d %H:%M", time.localtime(cp_mtime)), age))
                src_stale = False
                if os.path.exists(db_path):
                    meta["source_accessible"] = True
                    try:
                        src_mtime = os.path.getmtime(db_path)
                        src_stale = cp_mtime < src_mtime - 1
                        meta["source_stale"] = src_stale
                        print("  源库更新时间: %s（副本%s）" % (
                            time.strftime("%m-%d %H:%M", time.localtime(src_mtime)),
                            "早于源库，已过期" if src_stale else "不早于源库"))
                    except Exception:
                        pass
                if src_stale:
                    print("  ⚠️ 副本比源库旧！里面可能是**上一个账号**的 cookie。")
                elif not meta["source_accessible"] and age > COPY_STALE_MIN:
                    print("  ⚠️ 副本已 %.0f 分钟未更新，"
                          "里面可能是**上一个账号**的 cookie！" % age)
                if src_stale or (not meta["source_accessible"] and age > COPY_STALE_MIN):
                    print("     如果你刚在 Via 里登录了新号，请先重新复制再跑：")
                    print("       shell: cp %s '%s' && chmod 666 '%s'"
                          % (db_path, local, local))
                    print("     （副本只有重新复制才会更新；直接重跑本命令读的还是旧的）")
            except Exception:
                pass
        except Exception as e:
            print("  ⚠️ 读副本失败: %s" % str(e)[:60])

    if not ok:
        print("❌ 读不到 Via 数据库：%s" % db_path)
        print("")
        print("  在 Operit 里先执行（带 root 的 shell）：")
        print("    mkdir -p '%s'" % TMP_DIR)
        print("    cp %s '%s'" % (db_path, local))
        print("    chmod 666 '%s'" % local)
        print("  然后重跑本命令。")
        return None
    for f in os.listdir(tmpd):
        os.chmod(os.path.join(tmpd, f), 0o644)

    conn = sqlite3.connect(os.path.join(tmpd, "Cookies"))
    rows = conn.execute(
        "select host_key, name, value from cookies "
        "where host_key like '%chaoxing%'").fetchall()
    conn.close()
    shutil.rmtree(tmpd, ignore_errors=True)

    if not rows:
        print("❌ Via 里没有 chaoxing 的 cookie")
        print("   请先用 Via 打开并登录学习通")
        return None

    items = []
    for host, name, val in rows:
        if val:
            items.append((host, name, val))
    print("  从 Via 读到 %d 个 chaoxing cookie（明文 %d）" % (len(rows), len(items)))

    jar = _jar_from_cookie_list(items)

    # 额外防线：读到的 _uid 与当前 cookies.json 不同时，明确提醒。
    # 这是最容易「以为换了号、其实还在旧号」的地方。
    try:
        new_uid = _uid_of(jar)
        if new_uid and os.path.exists(COOKIE_FILE):
            old_uid = _uid_of(_load_jar())
            if old_uid and old_uid != new_uid:
                print("  账号变化: %s → %s" % (old_uid, new_uid))
                if used_copy:
                    print("  ⚠️ 本次用的是副本，请确认真的是你想要的新账号。"
                          "若不对，重新复制 Via 数据库后再跑。")
    except Exception:
        pass

    return jar


def cmd_via(args):
    print("=== 从 Via 浏览器读取 cookie ===")
    jar = via_cookies()
    if not jar:
        return 1
    meta = dict(LAST_VIA_META or {})
    used_copy = bool(meta.get("used_copy"))
    copy_age = float(meta.get("copy_age_min") or 0)
    stale_copy = bool(meta.get("source_stale")) or \
        (used_copy and copy_age > COPY_STALE_MIN)

    # 汇总关键 cookie 检查
    flat = {}
    for dom, cks in jar.items():
        for k, v in cks.items():
            flat.setdefault(k, v)
    got = [k for k in KEY_COOKIES if k in flat]
    print("  关键 cookie: %s" % (", ".join(got) if got else "无"))
    if not got:
        print("❌ 没有关键登录 cookie，Via 里可能没登录")
        return 1

    ok, msg = check_login(jar)
    print("  验证: %s" % msg)
    if not ok:
        print("❌ 验证失败，未保存")
        return 1

    # 读到的账号与当前 cookies.json 不同 → 视为"用户换了号"，直接采用。
    # 为什么这么改（2026-10-22 踩坑）：
    # 旧逻辑是「现有 cookie 有效就不覆盖」，结果用户刚登录新号，
    # login via 读到新号却因为旧号仍有效而被挡下，输出
    #   「当前 cookies.json 仍然有效，未覆盖（加 --force 强制覆盖）」
    # 看起来正常，实际还在旧号上，非常容易误判。
    # v4 修正：uid 不同**且来源新鲜**才自动覆盖；来源是旧副本时一律要求 --force，
    # 否则「旧副本里的旧号」会把当前有效的新号反向覆盖掉。
    cur_uid = ""
    new_uid = _uid_of(jar)
    if os.path.exists(COOKIE_FILE):
        old = _load_jar()
        cur_uid = _uid_of(old) or ""
        if (not args.force and new_uid and cur_uid and new_uid == cur_uid):
            okt, _ = check_login(old)
            if okt:
                print("  当前 cookies.json 仍然有效且是同一账号（%s），未覆盖"
                      % cur_uid)
                print("  如确需重写，加 --force")
                return 0
        if new_uid and cur_uid and new_uid != cur_uid:
            if stale_copy and not args.force:
                print("  ⚠️ 本次读的是**旧副本**（%s），检测到 uid 不同但拒绝自动覆盖。"
                      % ("比源库旧" if meta.get("source_stale")
                         else "%.0f 分钟未更新" % copy_age))
                print("     先重新复制 Via 数据库；确要覆盖请加 --force")
                return 1
            print("  检测到换号: %s → %s，将覆盖并归档旧账号" % (cur_uid, new_uid))
        elif not new_uid:
            # 读不到 uid 时退回旧保护，避免把好账号盖成坏数据
            if not args.force:
                okt, _ = check_login(old)
                if okt:
                    print("  ⚠️ 读不到新 cookie 的 uid，无法确认是否换号；"
                          "当前 cookies.json 有效，未覆盖（加 --force 强制覆盖）")
                    return 0
        elif not cur_uid:
            # 旧 cookies.json 有效但没有 _uid：无法判断是否换号，优先保护旧号
            if not args.force:
                okt, _ = check_login(old)
                if okt:
                    print("  ⚠️ 旧 cookies.json 有效但缺少 _uid，无法判断是否换号；"
                          "未覆盖（加 --force 强制覆盖）")
                    return 0

    # 保留旧账号：覆盖前先备份 cookies.json，再按 uid 归档
    if os.path.exists(COOKIE_FILE):
        bak = backup_cookie_file()
        if bak:
            print("  旧 cookies.json 已备份: %s" % os.path.basename(bak))
        old = _load_jar()
        if _uid_of(old):
            p = archive_account(old)
            print("  旧账号已归档: %s" % os.path.basename(p))
        else:
            print("  ⚠️ 旧 cookies.json 没有 _uid，已备份但不能按 uid 归档")

    _save_jar(jar)
    print("✅ 已保存到 %s" % COOKIE_FILE)

    # 新账号也归档一份
    p = archive_account(jar, args.account or "")
    print("✅ 已归档: %s" % _relpath(p))
    if args.account:
        print("   账号标签: %s" % args.account)
    return 0


# ---------------------------------------------------------------- 电脑：浏览器

def _find_browser():
    """找一个可用的 Chromium 系浏览器。"""
    cands = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/bin/microsoft-edge",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ]
    for p in cands:
        if os.path.exists(p):
            return p
    for name in ("google-chrome", "chromium", "chromium-browser",
                 "microsoft-edge", "msedge", "chrome"):
        w = shutil.which(name)
        if w:
            return w
    return None


def _free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _cdp_get(url, timeout=5):
    """读 CDP 的 HTTP 端点（/json/list、/json/version）。

    不要手工加 Host 头 —— urllib 自己会按 url 写好；
    手工指定容易在不同浏览器/代理下出问题。
    """
    import urllib.request
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def _ws_recv(sock):
    """极简 WebSocket 帧读取（只处理文本帧，不分片）。"""
    import struct

    def readn(n):
        buf = b""
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise IOError("socket closed")
            buf += chunk
        return buf

    h = readn(2)
    ln = h[1] & 0x7F
    if ln == 126:
        ln = struct.unpack(">H", readn(2))[0]
    elif ln == 127:
        ln = struct.unpack(">Q", readn(8))[0]
    payload = readn(ln)
    return payload.decode("utf-8", "ignore")


def _ws_send(sock, msg):
    import os as _os
    import struct
    data = msg.encode("utf-8")
    mask = _os.urandom(4)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    header = bytearray([0x81])
    ln = len(data)
    if ln < 126:
        header.append(0x80 | ln)
    elif ln < 65536:
        header.append(0x80 | 126)
        header += struct.pack(">H", ln)
    else:
        header.append(0x80 | 127)
        header += struct.pack(">Q", ln)
    header += mask
    sock.sendall(bytes(header) + masked)


def _cdp_cookies(ws_url):
    """通过 CDP 拿所有 cookie。"""
    import socket
    from urllib.parse import urlparse

    u = urlparse(ws_url)
    host, port = u.hostname, u.port or 80
    path = u.path + ("?" + u.query if u.query else "")

    sock = socket.create_connection((host, port), timeout=15)
    import base64
    key = base64.b64encode(os.urandom(16)).decode()
    req = (
        "GET %s HTTP/1.1\r\n"
        "Host: %s:%d\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Key: %s\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n" % (path, host, port, key)
    )
    sock.sendall(req.encode())
    # 跳过握手响应
    buf = b""
    while b"\r\n\r\n" not in buf:
        buf += sock.recv(4096)

    _ws_send(sock, json.dumps({"id": 1, "method": "Network.getAllCookies"}))
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            msg = _ws_recv(sock)
        except Exception:
            break
        try:
            data = json.loads(msg)
        except Exception:
            continue
        if data.get("id") == 1:
            sock.close()
            # 可能是 {"result": {...}} 也可能是 {"error": {...}}
            if data.get("error"):
                return []
            res = data.get("result") or {}
            return res.get("cookies") or []
    sock.close()
    return []


def browser_cookies(args):
    """拉起浏览器让用户登录，然后通过 CDP 读 cookie。"""
    exe = _find_browser()
    if not exe:
        print("❌ 没找到 Edge / Chrome")
        print("   请安装 Edge 或 Chrome，或改用 import 模式手动粘贴")
        return None

    port = _free_port()
    profile = tempfile.mkdtemp(prefix="cx_login_")
    print("=== 打开浏览器登录 ===")
    print("  浏览器: %s" % exe)
    print("  配置目录: %s（临时）" % profile)
    print()

    cmd = [
        exe,
        "--user-data-dir=%s" % profile,
        "--remote-debugging-port=%d" % port,
        # Chrome/Edge 111+ 需要显式允许来源，否则 WebSocket 握手直接 403
        "--remote-allow-origins=*",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=LockProfileCookieDatabase",
        LOGIN_URL,
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)

    # 等 CDP 端口就绪，并挑一个**页面级**的 ws 地址。
    # /json/version 给的是浏览器级目标，Network.getAllCookies 在它上面
    # 未必可用；用 /json/list 里的页面目标最稳。
    ws_url = None
    for _ in range(60):
        time.sleep(0.5)
        try:
            raw = _cdp_get("http://127.0.0.1:%d/json/list" % port)
            tabs = json.loads(raw)
            cands = [t for t in tabs
                     if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
            if cands:
                # 优先挑已经打开 chaoxing 的那个标签
                prefer = [t for t in cands
                          if "chaoxing" in (t.get("url") or "")]
                ws_url = (prefer or cands)[0]["webSocketDebuggerUrl"]
                break
            # 退路：浏览器级目标（部分浏览器只在 version 里给 ws）
            raw2 = _cdp_get("http://127.0.0.1:%d/json/version" % port)
            info = json.loads(raw2)
            ws_url = info.get("webSocketDebuggerUrl")
            if ws_url:
                break
        except Exception:
            continue
    if not ws_url:
        print("❌ 浏览器调试端口没起来")
        try:
            proc.terminate()
        except Exception:
            pass
        shutil.rmtree(profile, ignore_errors=True)
        return None

    print("  请在弹出的浏览器里登录学习通。")
    print("  登录完成后回到这里按回车（或直接等待自动检测）。")
    print()

    # 轮询检测登录
    jar = None
    last_n = -1
    for i in range(args.timeout):
        time.sleep(1)
        cookies = _cdp_cookies(ws_url)
        if not cookies:
            continue
        items = [(c.get("domain") or "", c.get("name") or "",
                  c.get("value") or "")
                 for c in cookies if "chaoxing" in (c.get("domain") or "")]
        if len(items) != last_n:
            last_n = len(items)
            print("  检测到 %d 个 chaoxing cookie..." % len(items))
        # 关键 cookie 齐了才验证，数量门槛不用硬编码
        flat = {n: v for _, n, v in items}
        hit = [k for k in KEY_COOKIES if k in flat]
        if hit:
            jar = _jar_from_cookie_list(items)
            ok, msg = check_login(jar)
            if ok:
                print("  关键 cookie: %s" % ", ".join(hit))
                print("  验证: %s" % msg)
                break
            jar = None
        if i and i % 20 == 0:
            print("  仍在等待登录...（%d 秒）" % i)

    try:
        proc.terminate()
        # Windows 上浏览器退出较慢，等它真正写完 profile 再删目录
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
            try:
                proc.wait(timeout=3)
            except Exception:
                pass
    except Exception:
        pass
    # 浏览器可能还占着文件，rmtree 失败就重试几次
    for _ in range(3):
        if not os.path.exists(profile):
            break
        shutil.rmtree(profile, ignore_errors=True)
        if os.path.exists(profile):
            time.sleep(0.5)

    if not jar:
        print("❌ 没拿到有效登录态")
        return None
    return jar


def cmd_browser(args):
    jar = browser_cookies(args)
    if not jar:
        return 1
    total = sum(len(v) for v in jar.values())
    ok, msg = check_login(jar)
    print("  验证: %s" % msg)
    if not ok:
        print("❌ 登录态验证失败，未保存（cookie 可能不完整，可重试）")
        return 1
    if not _acquire_lock("cmd_browser"):
        return 9
    try:
        old_note, p, aerr = save_and_archive(jar)
    finally:
        _release_lock()
    if old_note:
        print("  旧账号已归档: %s" % old_note)
    print("✅ 已保存 %d 个 cookie 到 %s" % (total, COOKIE_FILE))
    if p:
        print("✅ 已归档: %s" % _relpath(p))
    elif aerr:
        print("⚠️ 归档失败（不影响使用）: %s" % aerr)
    return 0


# ---------------------------------------------------------------- 手动导入

def parse_cookie_string(text):
    """解析 F12 复制的 Cookie 串 或 浏览器导出的 JSON。"""
    text = text.strip()
    # JSON 形式
    if text.startswith("{") or text.startswith("["):
        try:
            data = json.loads(text)
        except Exception:
            data = None
        if isinstance(data, list):
            items = [(c.get("domain") or c.get("host", ""),
                      c.get("name", ""), c.get("value", ""))
                     for c in data if c.get("name")]
            return _jar_from_cookie_list(items)
        if isinstance(data, dict):
            # 已经是 {domain: {name: value}}
            if all(isinstance(v, dict) for v in data.values()):
                return data
            # 或者是 {name: value}
            items = [(".chaoxing.com", k, str(v)) for k, v in data.items()]
            return _jar_from_cookie_list(items)

    # 去掉 F12「Cookie: ...」前缀 / curl -H 'Cookie: ...' 外壳
    # （否则第一个 cookie 的名字会变成 "Cookie: xxtenc" 这种脏值）
    if re.search(r"(?i)\bcookie\s*:", text):
        text = re.split(r"(?i)\bcookie\s*:", text, maxsplit=1)[1]
    text = text.strip().strip("'\"").strip()

    # 纯 cookie 串: a=1; b=2; c=3
    pairs = []
    for part in re.split(r"[;\n]", text):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        k, v = k.strip(), v.strip()
        if k:
            pairs.append((".chaoxing.com", k, v))
    return _jar_from_cookie_list(pairs)


def cmd_import(args):
    if args.file:
        text = open(args.file, encoding="utf-8", errors="ignore").read()
    else:
        print("请粘贴 Cookie（整行），然后按 Ctrl-D 结束：")
        text = sys.stdin.read()
    if not text.strip():
        print("❌ 内容为空")
        return 1
    jar = parse_cookie_string(text)
    if not jar:
        print("❌ 解析失败，没找到 cookie")
        return 1
    total = sum(len(v) for v in jar.values())
    print("  解析到 %d 个 cookie" % total)
    ok, msg = check_login(jar)
    print("  验证: %s" % msg)
    if not ok and not args.force:
        print("❌ 验证失败，未保存（加 --force 强制保存）")
        return 1
    old_note, p, aerr = save_and_archive(jar)
    if old_note:
        print("  旧账号已归档: %s" % old_note)
    print("✅ 已保存到 %s" % COOKIE_FILE)
    if p:
        print("✅ 已归档: %s" % _relpath(p))
    elif aerr:
        print("⚠️ 归档失败（不影响使用）: %s" % aerr)
    return 0


# ---------------------------------------------------------------- 检查

def cmd_check(args):
    jar = _load_jar()
    if not jar:
        print("❌ 还没有 cookies.json")
        return 1
    total = sum(len(v) for v in jar.values())
    print("cookies.json: %d 个域名, %d 个 cookie" % (len(jar), total))
    ok, msg = check_login(jar)
    print("状态: %s" % ("✅ " + msg if ok else "❌ " + msg))
    return 0 if ok else 1


def cmd_whoami(args):
    jar = _load_jar()
    if not jar:
        print("❌ 还没有 cookies.json")
        return 1

    # puid 直接从 cookies.json 取，不依赖任何网络请求
    uid = ""
    for dom, kv in jar.items():
        for k in ("_uid", "UID"):
            if kv.get(k):
                uid = kv[k]
                break
        if uid:
            break

    s = _make_session(jar)
    ok, msg = check_login(jar)
    nm = fetch_realname(s)
    print("puid: %s" % (uid or "(未知)"))
    print("姓名: %s" % (nm or "(取不到)"))
    print("状态: %s %s" % ("✅" if ok else "❌", msg))
    if not ok:
        return 1

    # 课程列表（顺便验证业务接口）
    try:
        r2 = s.get("https://mooc1-api.chaoxing.com/mycourse/backclazzdata?view=json&rss=1",
                   timeout=25, allow_redirects=False)
        data = r2.json()
        names = []
        for ch in data.get("channelList") or []:
            for item in (ch.get("content", {}).get("course", {}).get("data") or []):
                nm = item.get("name") or ""
                if nm:
                    names.append(nm)
        print("课程数: %d" % len(names))
        for nm in names:
            print("  - %s" % nm)
    except Exception as e:
        print("课程数: (获取失败 %s)" % str(e)[:40])
    return 0


def cmd_accounts(args):
    """列出所有已归档账号。"""
    rows = list_accounts()
    if not rows:
        print("还没有归档账号。登录（via / browser / import）成功后会自动归档。")
        return 0
    cur = _uid_of(_load_jar())
    # 给索引里缺姓名的账号补一次（每号一次请求，一般只有几个号）
    if not args.no_name:
        idx = None
        for r in rows:
            if not r["exists"]:
                continue
            try:
                jar = json.load(open(r["path"], encoding="utf-8"))
            except Exception:
                continue
            st = probe_account(jar)
            r["api"] = st["api"]
            r["portal"] = st["portal"]
            if st["realname"] and st["realname"] != r.get("realname"):
                r["realname"] = st["realname"]
                if idx is None:
                    idx = _load_index()
                if r["uid"] in idx:
                    idx[r["uid"]]["realname"] = st["realname"]
                    _save_index(idx)
    print("已归档账号 %d 个：" % len(rows))
    print()
    print("%-12s %-10s %-10s %-8s %-20s" % (
        "uid", "姓名", "标签", "cookie", "保存时间"))
    print("-" * 78)
    for r in rows:
        mark = "  ← 当前" if r["uid"] == cur else ""
        if not r["exists"]:
            note = "  (文件缺失)"
        elif r.get("portal") is False:
            note = "  ⚠️门户已掉线（API 仍可用），重登可恢复姓名"
        elif r.get("portal") is None and not r.get("realname"):
            note = "  （姓名未知）"
        else:
            note = ""
        print("%-12s %-10s %-10s %-8s %-20s%s%s" % (
            r["uid"], r.get("realname") or "-", r["label"] or "-",
            r["cookies"], r["saved_at"], note, mark))
    return 0


def cmd_use(args):
    """切换当前账号。"""
    ok, msg, uid = activate_account(args.key)
    if not ok:
        print("❌ %s" % msg)
        return 1
    print("✅ %s" % msg)
    _ok, vmsg = check_login()
    print("验证: %s" % vmsg)
    return 0 if _ok else 1


# ---------------------------------------------------------------- main

def login_main(argv=None):
    """登录子系统入口。argv=None 时解析 sys.argv[1:]（独立运行 login 子命令）。"""
    ap = argparse.ArgumentParser(description="学习通登录 / Cookie 获取")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("via", help="Android：从 Via 数据库读 cookie（需 root）")
    p.add_argument("--account", default="", help="账号标签（仅备注）")
    p.add_argument("--force", action="store_true", help="即使现有 cookie 有效也覆盖")
    p.set_defaults(func=cmd_via)

    p = sub.add_parser("browser", help="电脑：拉起浏览器登录后抓 cookie")
    p.add_argument("--timeout", type=int, default=180, help="等待登录秒数")
    p.set_defaults(func=cmd_browser)
    p = sub.add_parser("import", help="手动粘贴 Cookie 导入")
    p.add_argument("--file", default="", help="从文件读")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_import)
    p = sub.add_parser("check", help="检查 cookie 是否有效")
    p.set_defaults(func=cmd_check)
    p = sub.add_parser("whoami", help="显示当前登录账号")
    p.set_defaults(func=cmd_whoami)
    p = sub.add_parser("accounts", help="列出所有已归档账号")
    p.add_argument("--no-name", action="store_true",
                   help="不联网补姓名（只显示索引里已有的）")
    p.set_defaults(func=cmd_accounts)

    p = sub.add_parser("use", help="切换当前账号（uid 或标签）")
    p.add_argument("key", help="uid 或标签关键字")
    p.set_defaults(func=cmd_use)
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 1
    return args.func(args) or 0


# 写操作加互斥锁（防止快速连点 / 并发提交）。
# browser 在保存阶段自己加锁，不在整个登录等待期间占用锁。
cmd_apply = _write_locked(cmd_apply)
cmd_redo = _write_locked(cmd_redo)
cmd_via = _write_locked(cmd_via)
cmd_import = _write_locked(cmd_import)
cmd_use = _write_locked(cmd_use)


if __name__ == "__main__":
    sys.exit(main())