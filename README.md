# 学习通（超星）作业工具

> ⚠️ **免责声明**：本项目仅供学习与技术研究使用。使用本工具可能违反平台用户协议，账号风险与使用后果由使用者自行承担。请勿用于商业售卖或代刷牟利。

纯 cookie 驱动的学习通作业工具，支持读题、作答、交卷、读标准答案、重做。
日常使用不需要抓 App 包；换电脑 / cookie 过期时可用 `login browser`（可选，不依赖它也能用）。

> **版本：2026-12-08 v27** — 只读页只显示本人提交的答案；整卷表单保存/提交； — 只读页题型与上次答案可读；整卷表单保存/提交； — 已交卷主观题支持只读读题；整卷表单保存/提交； — 主观题改为整卷表单保存/提交，解决第三大题之后存不进去； — 主观题保存后回读校验，避免“保存成功但交卷空白”； — 主观题（简答/论述）可读题、可保存、可交卷；已完成作业按只读详情正常取题。 — 适配学习通主观题（简答/论述）：可读题、可保存文本答案；已完成作业按只读详情正常取题。 — 修复讨论模块教师提问型话题题干为空/数字（正文容器为空时改用标题当题干）；已完成作业按只读详情正常取题。

> **发布包说明**：ZIP 只包含代码和文档，不包含 `cookies/`、`data/`、题库缓存或任何账号数据；首次使用请先执行登录/导入。

---

## 安装

只有两个第三方依赖，其余全是标准库。

```bash
pip install requests pycryptodome
```

| 包 | 版本 | 用途 |
|---|---|---|
| `requests` | >=2.28 | 所有 HTTP 请求、Session / cookie jar |
| `pycryptodome` | >=3.15 | 账号密码 AES 加密（`cx.py` 的 `aes_enc`） |

> ⚠️ 是 **`pycryptodome`**，不是 `pycrypto`。后者已停止维护、Python 3.10+ 装不上；
> 两者导入名同为 `Crypto`，会互相冲突，环境里只留 `pycryptodome`。

**验证依赖是否装全：**

```bash
python3 -c "import requests, Crypto; from Crypto.Util.Padding import pad; print('deps OK')"
```

输出 `deps OK` 即可。缺 `Crypto` 会在启动 `cx.py` 时直接报
`ModuleNotFoundError: No module named 'Crypto'`。

---
## 快速开始

```bash
cd /sdcard/网课工具/学习通/chaoxing

# 1. 看有哪些作业
python3 cx.py list

# 2. 读题目
python3 cx.py paper <courseId> <workId> <enc_task> --class-id <classId> --user-id <uid>

# 3. 看作业状态
python3 cx.py status <courseId> <workId> <enc_task> --class-id <classId> --user-id <uid>
```

---

## 登录 / Cookie

所有功能都靠 `cookies.json` 里的登录态驱动。失效时用 `cx.py login` 重新获取。

### 安卓：从 Via 浏览器读取

**推荐流程**（Operit 环境）：

```bash
# 1. 用带 root 的 shell 把 Via 数据库复制出来
mkdir -p "/sdcard/网课工具/学习通/chaoxing/data/tmp"
cp /data/data/mark.via/app_webview/Default/Cookies \
   "/sdcard/网课工具/学习通/chaoxing/data/tmp/via_ck.db"
chmod 666 "/sdcard/网课工具/学习通/chaoxing/data/tmp/via_ck.db"

# 2. 在 proot 终端里读取并保存
cd /sdcard/网课工具/学习通/chaoxing
python3 cx.py login via --force
```

输出：

```
=== 从 Via 浏览器读取 cookie ===
  使用已复制的副本: .../data/tmp/via_ck.db
  从 Via 读到 70 个 chaoxing cookie（明文 70）
  关键 cookie: xxtenc, _uid, vc3, uf, p_auth_token
  验证: 已登录  uid=111111111  课程通道=1
✅ 已保存到 .../cookies.json
```

如果不加 `--force`：同账号且旧 cookie 有效时跳过覆盖；换号且来源新鲜时自动覆盖并归档旧号；
来源是旧副本时拒绝自动覆盖（详见下文「多账号：自动归档」的覆盖策略表）。

> ⚠️ **Via 的 cookie 不会立刻落盘**
>
> Chromium 内核浏览器把 cookie 存在内存里，要等**页面失焦 / 切后台 / 关闭浏览器**
> 才写进 `Cookies` 数据库。登录完马上去读，读到的是旧数据。
>
> 判断方法：
> ```bash
> stat -c '%y' /data/data/mark.via/app_webview/Default/Cookies
> ```
> 如果时间没更新到刚才登录的时间点，让用户**按 Home 键把 Via 切到后台**，
> 等几秒再复制即可，**不需要重新登录**。

### 电脑：拉起浏览器登录

```bash
python3 cx.py login browser
```

会弹出一个**临时配置**的 Edge/Chrome 窗口，打开学习通登录页。你登录完，
脚本会自动检测到登录态并保存 cookie，然后关闭浏览器、删除临时配置。

```bash
python3 cx.py login browser --timeout 300   # 等待 5 分钟
```

支持自动查找：Edge、Chrome（Windows / Linux / macOS）。

**原理**：临时 profile + `--remote-debugging-port` + `--remote-allow-origins`，
用 CDP 的 `Network.getAllCookies` 读 cookie。不用解密 Cookies 数据库，
也不用担心 DPAPI / App-Bound Encryption。

**三个关键实现细节**（少一个就跑不通）：

1. **必须加 `--remote-allow-origins=*`**
   Chrome/Edge 111+ 起，不带这个参数时 WebSocket 握手会直接返回 **403**，
   表现是"端口起来了但读不到 cookie"。

2. **必须用 `/json/list` 找页面级 ws，不能用 `/json/version`**
   `/json/version` 给的是**浏览器级**目标，`Network.getAllCookies`
   在它上面未必可用。`/json/list` 里的 `type == "page"` 目标最稳，
   而且能优先挑已经打开 chaoxing 的那个标签。

3. **关闭浏览器要 `wait()` 再删目录**
   Windows 上 `terminate()` 之后浏览器不会立刻退出，直接 `rmtree`
   会因文件被占用失败。现在会 `wait(timeout=5)` → 不行再 `kill()` → 重试删除。

### 手动导入

F12 复制 Cookie 串，或浏览器插件导出的 JSON：

```bash
python3 cx.py login import --file ck.txt
# 或直接粘贴（Ctrl-D 结束）
python3 cx.py login import
```

支持三种格式：
- `a=1; b=2; c=3`（F12 复制的字符串）
- `{"a": "1", "b": "2"}`（name → value）
- `[{domain, name, value}, ...]`（插件导出）

### 检查登录态

```bash
python3 cx.py login check    # 是否有效
python3 cx.py login whoami   # 当前账号 puid
```

### 多账号：自动归档，不再覆盖

每次 `cx.py login via` / `browser` / `import` 保存 cookie 时：

- 覆盖前先把**旧的** `cookies.json` 归档到 `accounts/<uid>.json`
- 保存后把**新的**号也归档一份
- **自动联网取真实姓名**，一起写进索引
- 更新 `accounts/index.json`（姓名 / 标签 / 时间 / cookie 数）

所以换号登录**不会丢掉之前的账号**，而且一眼能看出是谁的。

```bash
python3 cx.py login accounts          # 列出所有账号，带姓名，「← 当前」标现在的
python3 cx.py login use 张三         # 按姓名切（推荐）
python3 cx.py login use 111111111     # 也可以按 uid
python3 cx.py login whoami            # 显示 puid + 姓名 + 课程
```

实测输出：

```
uid          姓名         标签         cookie   保存时间
------------------------------------------------------------------------------
111111111    -          -          32       2026-10-21 13:05:16   ⚠️门户已掉线（API 仍可用），重登可恢复姓名
222222222    张三        新号测试       33       2026-10-21 13:05:16   ← 当前
```

目录结构：

```
cookies/
  cookies.json      # 当前生效的登录态
  accounts/
    index.json        # 账号索引（uid -> 姓名/标签/时间/cookie 数）
    111111111.json    # 每个号一份完整 cookie
    222222222.json
```

#### 姓名是怎么取的

来源是 `https://i.chaoxing.com/base` 里的：

```html

<h3 aria-label="账号：张三" tabindex="0">张三</h3>

```

**关键前提：这个页面必须用 PC 的 UA 请求。**
用 Android UA 会拿到精简移动版（约 14KB，没有用户信息区），
换 `Windows NT 10.0 / Chrome` 才给完整版（约 84KB）。
这是「浏览器里看得到姓名、脚本却取不到」的真正原因。

#### ⚠️ 门户掉线要能看出来

实测遇到过一个号：`mooc1-api` 业务接口**仍然可用**（刷课、作业都正常），
但 `i.chaoxing.com` 门户已经掉线（访问显示「用户登录」页）。
这时姓名取不到，列表里会明确标注：

```
⚠️门户已掉线（API 仍可用），重登可恢复姓名
```

**不要把这个当成「这个人没有名字」**，也不要因此判定整个 cookie 失效。
业务照常能跑，只是姓名和门户页面用不了。

加 `--no-name` 可以跳过联网探测，只看索引里已有的信息：

```bash
python3 cx.py login accounts --no-name
```

### 待办作业的归属

`stu-work` 接口返回的是**全部待办**，不按课程过滤（传假 `courseId` 也返回同样数据）。
所以 `list` 只请求一次，再按每条作业 `data` URL 里自带的 `courseId` 归位：

```
=== 待办作业（共 2 份）===
  示例课程A:
    [未提交] 第一章选择题  workId=300000003  enc=1234567890ab
    [已完成] 导论  workId=300000004  enc=abcdef123456
```

多门课的账号（实测 7 门）下，不会再出现「每门课都显示同样作业」的假象。

### 交卷流程

`apply` 和 `apply --commit` 是两个不同动作，推荐分两步走：

```bash
# 1. 只保存，不交卷（可以反复跑，答案会覆盖）
python3 cx.py apply 100000001 300000003 --class-id 200000002 --plan plan.json

# 2. 回读核对没问题后，再交卷
python3 cx.py apply 100000001 300000003 --class-id 200000002 --plan plan.json --commit --yes
```

`--commit` 内部会：

1. 先把 25 题全部用 `tempSave=true` 保存一遍（保证答案齐全）
2. **只要有一题失败就不交卷**（避免交上去是残缺卷）
3. 全部成功才单独发**一次**交卷请求
4. 交卷后回查 `answer URL`：`status` 用参数解析（不依赖顺序），
   `status=1` 才算成功；URL 与响应 `stuStatus` 冲突时报「状态不一致，请人工确认」

> 为什么不是逐题交卷：带 `tempSave=false` 提交时，服务端收到第一个请求就交卷了，
> 后面 24 个请求全返回「作业已完成，无法提交」，白打请求还刷一屏假失败。

### 一个必须记住的参数：`source=1`

提交接口 `doNormalHomeWorkSubmit` 的 `source` 字段**必须传 `"1"`**。

页面隐藏域里写的是 `value="0"`，照抄它会导致**每一题**都返回：

```json
{"msg": "无效的作答记录", "status": false}
```

改成 `"1"` 立刻成功。这个坑只在「新账号 + 全新未作答的作业」上触发，
之前跑已提交过的作业时碰不到。现在已锁死在 `build_form()` 里，不用手动管。

### 关键 cookie 说明

判断登录态看这几个（至少要有）：

| Cookie | 作用 |
|---|---|
| `xxtenc` | 账号加密标识 |
| `_uid` / `UID` | 用户 puid |
| `vc3` | 会话校验 |
| `uf` | 用户信息 |
| `p_auth_token` | 鉴权令牌 |

Via 出去的学习通 cookie 通常有 **70+ 个**（分属 27 个域名）。
全都要保存，不能只挑几个——不同接口依赖不同域名下的 cookie。

---

| 命令 | 作用 | 是否写数据 |
|---|---|---|
| `list` | 课程 + 待办作业列表 | 只读 |
| `inbox` | **历史作业总览**：所有作业的分数 / 状态 / 重做次数 | 只读 |
| `paper` | 读取题目和选项 | 只读 |
| `status` | 单个作业详情：分数、剩余重做次数、作答 URL | 只读 |
| `banksize` | 本地题库统计 | 只读 |
| `prompt` | 导出题目给 agent/AI 作答 | 只读 |
| `std` | 读批阅页的标准答案（含文本） | 只读 |
| `plan` | 生成作答计划（批阅页文本 → 题库文本 → 题库字母） | 只读 |
| `solve` | 用本地题库 / 答案文件生成计划（支持控分） | 只读 |
| `apply` | 填答案 / 交卷 | **写** |
| `redo` | 申请重做（**必须带 cpi**） | **写** |

> `paper` / `prompt` 遇到已过时效/已交卷的作业会自动改读“作业详情”页，
> 仍能查看完整题目，但题目带 `review_only` 标记；`apply` 会自动拒绝保存/交卷。

### `inbox` 与 `status` 的区别

| | `inbox` | `status` |
|---|---|---|
| 范围 | 全部课程全部作业 | 单个作业 |
| 信息 | 状态 + 分数 + 重做次数 | 详情 + 作答URL |
| 用途 | 「哪些做完了、多少分」 | 「这一份能不能重做」 |

`inbox` 结果同时写入 `inbox.json`。

### 读真实分数：`inbox --scores`

**默认不开启**，因为作业列表接口不返回分数，只能逐份去批阅页算。

```bash
python3 cx.py inbox            # 快，分数列显示 —（列表接口没有分数）
python3 cx.py inbox --scores   # 慢，每份作业多一次请求，能拿到真实分数
```

实测输出：

```
第一章选择题
  状态: 已完成   分数: 100(批阅页累加)  可重做(剩10次)
```

原理：批阅页每题都写着 `，得<span class="font40"> 4 </span>分`，
把 25 题累加就是总分（实测 4 × 25 = 100，与 App 显示一致）。

注意两点：

- **未批阅/未提交的作业拿不到分数**，仍显示 `—`，这是正常的
- 详情页 URL 里没有 `answerId` 时无法定位批阅页，
  可以用 `--work-answer-id <id>` 手动指定

---

## 完整流程（首答 → 拿答案 → 重做满分）

这是本工具最好用的玩法。**先随便交一次拿到标准答案，再重做拿满分。**

### 首次答题的三个规律（实测确认）

真机用一个从没做过题的账号跑完，确认了下面几条，**写脚本前必须知道**：

1. **未作答的题，`selected` 一定是空**。
   如果读到 `A,B,C,D` 这种「全选」，那是解析 bug（见 AGENTS.md 坑 14），
   不是页面真有答案。判据是选项 class 里有没有 `checked`。
2. **`std` 拿不到标准答案**。批阅页要等交卷后才填 `rightAnswerContent`，
   首次答题时 `std` 会直接报「批阅页没有任何标准答案」。
   此时只能走 `prompt` + AI 作答，或本地题库（`plan` 会自动回退到题库）。
3. **全部保存成功后，服务端自动交卷**。
   `apply` 跑完 25 题，`inbox` 立刻变「已完成」、`score` 为 `None`（待批阅），
   answer URL 出现 `status=1`。此时再 `apply` 会被直接拦下。

所以首次答题的正确顺序是：

```bash
paper  → 题目对不对
prompt → 导出给 AI（或直接 plan 走题库）
plan   → 生成计划，看清「答案来源」
apply  → 保存（注意：保存完成即自动交卷）
inbox  → 确认状态
std    → 等老师批阅后再读标准答案
```

### 第一步：读题

```bash
python3 cx.py paper 100000001 300000003 abcdef0123456789abcdef0123456789 \
    --class-id 200000002 --user-id 111111111 --out paper.json
```

### 第二步：让 agent / AI 作答

```bash
python3 cx.py prompt 100000001 300000003 abcdef0123456789abcdef0123456789 \
    --class-id 200000002 --user-id 111111111 --out prompt.json
```

输出格式：

```json
[
 {
  "no": 1,
  "qid": "<questionId>",
  "type": "1. 单选题",
  "multi": false,
  "stem": "中国共产党从成立之日起，就确立了( )的远大理想...",
  "options": [
   {"choice": "A", "text": "社会主义", "raw_text": "A.社会主义"},
   {"choice": "B", "text": "共产主义", "raw_text": "B.共产主义已选择"},
   {"choice": "C", "text": "中国特色社会主义", "raw_text": "C.中国特色社会主义"},
   {"choice": "D", "text": "资本主义", "raw_text": "D.资本主义"}
   ],
   "bank_hit": "B",
   "bank_hit_texts": ["共产主义"],
   "bank_hit_risk": false
  }
 ]
```

> `bank_hit` 已经按**当前页面的选项顺序**重新映射成字母（randomOptions 每次都会打乱选项，
> 不要直接抄题库里的旧字母）。`bank_hit_texts` 是题库答案文本，最权威；
> `bank_hit_risk=true` 表示该条字母不可信（题库只有旧字母/文本对不上），请按文本核对或继续搜题。

把这份 JSON 交给 agent 或 AI，让它把每题答案填成 `{题干: 答案文本}` 的 `answers.json`。

### 第三步：生成计划并交卷

```bash
python3 cx.py solve 100000001 300000003 abcdef0123456789abcdef0123456789 \
    --class-id 200000002 --user-id 111111111 \
    --answers answers.json --out plan.json

# 只保存不交卷
python3 cx.py apply 100000001 300000003 abcdef0123456789abcdef0123456789 \
    --class-id 200000002 --user-id 111111111 --plan plan.json

# 确认无误后交卷
python3 cx.py apply ... --plan plan.json --commit --yes
```

### 第四步：读回标准答案

```bash
python3 cx.py std 100000001 300000003 \
    --class-id 200000002 --work-answer-id <workAnswerId> --user-id 111111111
```

`enc_task` 现在是可选的，不给会自动从详情页提取。

### 第五步：申请重做（现在是可用的）

```bash
# 预览
python3 cx.py redo 100000001 300000003 --class-id 200000002

# 执行
python3 cx.py redo 100000001 300000003 --class-id 200000002 --yes
```

> `paper-name` 只查**学习通**待办；智慧树/Hike 课程（如高等数学）请用 `hike.py`，不要用本命令。


成功返回 `{"msg":"success!","status":1}`，作业立刻变成「未提交」，
`workAnswerId` 会自动从详情页取，`cpi` 也会自动查。

### 第六步：用标准答案生成全对计划并交卷

```bash
python3 cx.py plan 100000001 300000003 --class-id 200000002

# 先只保存，核对
python3 cx.py apply 100000001 300000003 --class-id 200000002 --plan plan.json

# 回读确认无误后交卷
python3 cx.py apply 100000001 300000003 --class-id 200000002 --plan plan.json --commit --yes

# 查最终结果
python3 cx.py inbox
```

`plan` 不给 `--work-answer-id` 也行，会自动降级到本地题库（答案文本）。

---

## 关键坑（血泪教训）

### ① 交卷返回 `stuStatus=5` 是假成功（最严重）

`apply --commit` 可能报告：

```
✅ 交卷成功  服务端返回: {'msg': 'success！', 'answerId': <answerId>,
                          'stuStatus': 5, 'status': True}
```

**但作业根本没交。** 平台列表仍是「待重做」，`answer URL` 里 `status=5`。

| 判据 | 真交卷 | 假成功 |
|---|---|---|
| `stuStatus` | **4** | 5 |
| `answer URL` 的 `status` | **1** | 5 |
| 作业列表 | 已完成 | 待重做 |

`status: True` 和 `success！` 在假成功时同样出现，**不可信**。

**根因**：旧代码用「第 1 题 + 空答案」提交换卷，字段不全。
官方是 `$('#submitTest').serialize()`，要提交当前页完整表单。

**已修**：改用最后一题页面的完整 fields + 该题真实答案交卷，
并回查 `answer URL` 确认 `status=1` 才算成功。

**2026-10-22 补修一处遗漏**：回查失败、且响应里没有 `stuStatus` 时，
原先直接 `return False, r`，`r` 里的 `msg='success！'` 会一路传到 `cmd_apply`
的打印中，看着仍像成功。现在改为返回固定文案
「交卷结果无法确认（answer URL 回查失败，且响应里没有 stuStatus）」。

**验证方法（必做）**：

```bash
python3 cx.py list        # 状态应显示「已完成」，不是「待重做」
```

批阅页能显示分数只说明「答案保存了」，**不代表「卷交了」**。

### ② 换账号时 `login via` 可能读到旧账号

Ubuntu 终端是 proot 环境，**看不到 `/data/data`**，所以每次都是读副本
`data/tmp/via_ck.db`。**这个副本只有重新复制才会更新。**

如果刚在 Via 登录了新号，却只跑 `login via`，读到的是**上一个账号**。

现在会提示：

```
副本复制于 10-22 02:48（180 分钟前）
⚠️ 副本已 180 分钟未更新，里面可能是**上一个账号**的 cookie！
```

**正确做法**（复制 + 登录是两步）：

```bash
# root shell
cp /data/data/mark.via/app_webview/Default/Cookies \
   '/sdcard/网课工具/学习通/chaoxing/data/tmp/via_ck.db'
chmod 666 '/sdcard/网课工具/学习通/chaoxing/data/tmp/via_ck.db'

# 然后（副本新鲜时，换号会自动覆盖并归档旧号）
python3 cx.py login via
python3 cx.py login whoami      # 必须核对 puid
```

**v4 覆盖策略**：

| 来源 | uid 相同 | uid 不同 |
|---|---|---|
| 新鲜（直接读源库 / 副本够新） | 旧 cookie 有效则不覆盖 | **自动覆盖 + 归档旧号** |
| **旧副本**（比源库旧或超过 10 分钟） | 同上，不覆盖 | **拒绝自动覆盖，要求 `--force`** |
| 读不到新 uid | 旧有效则不覆盖 | 旧有效则不覆盖 |
| 旧 cookies 无 `_uid` 但接口有效 | — | 不覆盖，要求 `--force` |

- 覆盖前一律备份 `cookies.json` → `cookies.json.bak.<时间戳>`；
- **旧副本 + uid 不同不自动覆盖**，防止旧副本里的旧号反向覆盖当前有效新号；
- `--force` 仍是「即使同账号/来源旧也强制重写」。

之前是「现有 cookie 有效就一律不覆盖」，导致刚登录新号却被挡下；v3 改成按 uid 自动覆盖，
v4 又补上了「旧副本不得自动覆盖」的安全边界。

### ③ 刚交完卷马上查分会误报「我的=(空)」

`apply --commit --yes` 刚返回「交卷成功」，立刻跑 `std` 可能看到：

```
题数: 25   对: 24   错: 1
 1 [错] 正确=D      我的=(空)      中国特色社会主义道路
```

**这不代表没保存成功。** 批阅页的「我的答案」字段刚交卷时还没生成，
等几秒重跑就是 25/25 全对。

`std` 现在会自动检测这种情况，等 3 秒重试最多 3 次，看到
`⏳ 批阅数据还没生成完整` 属正常，不是报错。

**真实分数**只认批阅页里每题的 `得 X 分`，`status` 和 `work_detail()['score']` 都拿不到分。

### ④ 已交卷时 `paper` 选项后的 `*` 不可信

`*` 是页面回显，可能不是本次提交的答案。**查真实作答请用 `std`。**

### ⑤ 选项是乱序的（randomOptions=true）

同一道题每次打开，A/B/C/D 对应的选项文本都不一样。

**绝对不能直接用字母作答**，必须用**答案文本**反查当前页面的选项。

```python
# ❌ 错：批阅页说 A，我就填 A
# ✅ 对：批阅页说"共产主义"，我在当前页面找"共产主义" → 是 B → 填 B
```

`plan` 命令已经处理了这一点（用文本匹配）。

### ⑥ 多选题不能带逗号

```python
# ❌ 错：  "B,C,D"
# ✅ 对：  "BCD"
```

单选题单字母 `A` 无影响，所以**只测单选题看不出这个 bug**。

### ⑦ 批阅页的 times 要取最新

`std` 默认自动读 `activeIndex`（最新记录索引）。
如果手动指定 `--times`，要注意那是**第几次作答记录**，不是题号。

### ⑧ 重做接口必须带 `cpi`（这个坑踩了很久）

```
GET /work/phone/redo
  courseId + classId + cpi + workId + workAnswerId   →  {"msg":"success!","status":1}
  （少 cpi，其它随便怎么组）                          →  {"msg":"重做失败","status":0}
```

之前漏了 `cpi`，试了 6 种组合全失败，误以为「纯 cookie 调不通、只能去 App 点」。
**加上 `cpi=<cpi>` 立刻就成功了**，并且立刻生效（作业变「未提交」，重做次数 -1）。

`cx.py redo` 会自动查 `cpi`，一般不用手动传。

### ⑨ 重做不会清零成绩

重做只是把作业重新打开，**最终成绩仍保留上一次的分数**。
实测重做后 `status` 显示「未提交」，但详情页「最终成绩」还是 100。

### ⑩ 「社会主义」和「中国特色社会主义」会撞车

同一题里这两个选项互为子串，如果答案文本是「社会主义」，
早期的「取第一个子串命中」逻辑会匹配错。

现在 `match_option()` 改为**取长度最接近的候选**，且出现并列歧义时直接放弃
（标记未解出），不会瞎猜。

### ⑪ 题库必须存「选项文本」，不能只存字母

`randomOptions=true` 下选项顺序每轮都变，只存字母等于赌运气。
`remember(..., texts=[...])` 会同时存文本，`plan` / `solve` 优先用文本重建。

### ⑫ 选项解析：空页面会产出「幽灵题」

`fetch_all` 早期无条件 `out.append(q)`。作业已交或参数不对时，
`doHomeWork` 返回的是空页（实测「导论」返回过 301 个空题），
于是解析出一堆 qid 为空、无选项的假题，一路带到 plan 里。

现在 `fetch_all` 会校验 `qid` 和 `options` 都存在才收，
连续 3 次解析失败就停，不再空转 300 次。

### ⑬ `logged_in()` 也踩过 `i.chaoxing.com/base` 的坑

`cx.py login` 修好之后，`cx.py` 里还留着一份旧实现：

```python
r = robust(s, "get", "https://i.chaoxing.com/base")
return "passport2.chaoxing.com" not in str(r.url)   # 永远 False
```

后果：`ensure_session()` 会误判未登录 → 去走账号密码登录 →
而你是 cookie 登录、没存密码 → 直接抛异常。

**同一段逻辑在两个文件里各写一遍，改一处漏一处。**
现在 `logged_in()` 也改成打 `backclazzdata` 业务接口。

### ⑭ `apply` 的「回写题库 N 条」会虚报

控分时故意答错的题**不入库**，但提示语直接用了「保存成功数」当回写数。
现在分成两行报：实际回写几条、几条故意错的未入库。

### ⑮ 选项文本是脏的：「A.社会主义已选择」

页面 `aria-label="选项..."` 返回的原文带字母前缀，当前勾选项还带「已选择」。
早期 `parse_question` 原样存进 `options[].text`，于是：

- `prompt.json` 里是 `"B.共产主义已选择"` —— AI 读了会被「已选择」误导
- 题库 `texts` 存进去也是脏的，25 条全是
- `paper` 输出要手动切 `text[2:]`，遇到「A股市场」这类正文会误切

现在 `parse_question` 里用 `_mk_option()` 统一清洗：

```python
{"choice": "B", "text": "共产主义", "raw_text": "B.共产主义已选择"}
```

`text` 干净、`raw_text` 保留原文，需要排查时还能看到页面原貌。
已有的题库数据也做了一次性清理（25 → 0 条脏数据）。

### ⑯ `paper` 里 `text[2:]` 的兼容切片已删

清洗前那段 `o["text"][2:] if o["text"][:1] == o["choice"]` 是必要的，
清洗后就变成冗余且危险（正文以字母开头会被误切）。已删除。

### ⑰ 题单解析不完整会被拦截（v4）

当前只支持**选择题 / 判断题（按 A/B 选项渲染）**。填空、主观题没有选项结构，
旧版会静默跳过；混有这类题的卷面就会出现「页面共 25 题，只解析出 22 题」，
继续跑会生成残缺计划、保存残缺答案、甚至交残缺卷。

v4 起 `paper` / `prompt` / `apply` 都直接报错并中止：

```
❌ 答题页解析不完整：页面共 25 题，只解析出 22 题。
   可能包含当前版本不支持的题型（填空题 / 主观题等），或页面结构已变化。
   已中止，避免生成残缺计划或交残缺卷。请先用 paper/prompt 核对题数。
```

含填空/主观题的作业当前版本**不支持自动作答**，需要人工处理；
纯选择/判断题作业不受影响。`apply` 还会校验「计划 qid 必须覆盖全部题目」。

### ⑱ 并发 / 快速连点会重复提交（v4 起加写锁）

`apply` / `redo` / `login via|browser|import|use` 使用 `data/.cx.lock` 文件锁：

- 同一时间只允许一个写命令；第二个进程输出「另一个 cx.py 正在执行写操作」并返回 **exit 9**；
- 正常结束自动删锁；进程被强杀留下的锁 30 分钟后自动清理；
- 读命令（`list` / `std` / `paper` / `prompt` / `plan` / `solve` 等）不受影响。

目的：防止快速连点 `redo` 消耗多次重做机会、或两个 `apply --commit` 并发提交。
浏览器登录只在保存阶段加锁，不会占着锁等用户登录。

---

## 参数速查

以「示例课程A - 第一章选择题」为例：

```
courseId       100000001
classId        200000002
workId         300000003
workAnswerId   <workAnswerId>
enc            74ec4a9722ec1ffbed40f2e9ba72d1de
encWork        7f8e5e204273d<answerId>e979f00f69c
enc_task       abcdef0123456789abcdef0123456789
cpi            <cpi>
userId         111111111
```

**注意**：`enc_task` 和 `enc` 是两个不同的值。

| 值 | 用在哪 |
|---|---|
| `enc_task` | 作业列表 / `mtaskmsgspecial` 详情页 |
| `enc` | 答题页 `doHomeWork` |

---

## 文件结构
```
chaoxing/
├── cx.py            单文件主程序（约 3700 行）
│                    ├─ HTTP 层      会话/cookie/课程列表/待办解析
│                    ├─ 本地题库     ans_bank.json 读写与检索
│                    ├─ 作业读写     读题/表单/提交/标准答案/详情/重做
│                    ├─ 作答引擎     计划生成/控分/文本匹配/批量应用
│                    ├─ CLI          11 个子命令
│                    └─ 登录子系统   cx.py login ...（Via/CDP/import/账号归档）
├── cookies/         【登录凭证】删了要重新登录
│   ├── cookies.json     当前登录态
│   ├── cookies.json.bak.<时间戳>  覆盖前自动备份（可删）
│   └── accounts/        多账号归档（<uid>.json + index.json）
└── data/            【运行时数据】
    ├── ans_bank.json    自动积累的题库
    ├── plan.json        生成的作答计划
    ├── inbox.json       历史作业缓存（自动生成）
    ├── tmp/             Via 数据库副本（via_ck.db，需手动 cp 刷新）
    └── .cx.lock         写操作互斥锁（运行中自动创建/删除）
```

> **2026-10-22 变更**：
> 1. 原 6 个模块（`server` / `cx_bank` / `cx_hw` / `cx_solve` / `cx` / `login`）已全部并入 `cx.py`，功能与命令不变。唯一调用变化：`python3 login.py xxx` → `python3 cx.py login xxx`。
> 2. 运行时数据分目录保存（仿智慧树结构）：登录凭证进 `cookies/`，题库与中间产物进 `data/`。目录会在启动时自动创建。
---

## 核心接口参考

### 读题

```
GET /mooc-ans/work/phone/doHomeWork
  courseId, classId, workId, workAnswerId, knowledgeid=0
  enc, mooc=1, source=0, index=N, checkIntegrity=true
```

`index` 是题号（从 0 开始），可以直接翻页读题，不需要提交。

### 保存 / 交卷

```
POST /mooc-ans/work/phone/doNormalHomeWorkSubmit?tempSave=true|false
```

表单字段（从页面 `#submitTest` 动态提取）：
`workRelationAnswerId` `knowledgeid` `enc` `encWork` `courseId`
`workRelationId`(=workId) `classId` `workTimesEnc`
`answer{qid}` / `answers{qid}`（多选带 s）`type{qid}` `score{qid}`
`questionId` `index` `tempSave`

### 读标准答案

```
GET /mooc-ans/work/phone/selectWorkQuestionYiPiYue
  courseId, classId, workAnswerId, workId
  mooc=, ut=s, isReport=false, times=N, isAccessibility=0, index=1
```

一次请求返回全部题目，格式：

```html
<div class="grayDiv">教师批阅</div>
<span class="greenColor rightAnswerContent">ABCD</span>
<span class="element-invisible-hidden">文本1; 文本2; 文本3; 文本4;</span>
<span class="redColor stuAnswerContent">B,C,D</span>
```

- `rightAnswerContent` → 正确答案字母
- `element-invisible-hidden` → 正确答案文本（**用这个，抗乱序**）
- `stuAnswerContent` → 我的答案

### 重做

```
GET /mooc-ans/work/phone/redo
  workId, classId, courseId, workAnswerId
```

`status == 1` 表示成功。纯 cookie 下会失败。

---

## 作业状态判定

看作业列表 `/mooc-ans/work/stu-work` 里的文本：

| 文本 | 含义 |
|---|---|
| 已完成 | 交卷成功 |
| 待重做 | 已提交但未达满分（某些课要求全对） |
| 未交 | 还没提交 |

**注意**：`stuStatus=5` 不代表交卷成功，它对应 `backdohereV2`（允许重做）。

---

## 控分功能

只适用于**允许部分得分**的课程。

> **政治类课程会被硬性拒绝。** 课程名命中 `NO_CONTROL_WORDS`
> （思想道德 / 马克思主义 / 近代史 / 现代史 / 党史 / 毛泽东 / 习近平 /
> 形势与政策 / 中国特色社会主义 / 政治 / 法治 / 思政）时，
> 传 `--score` 或 `--wrong` 会直接报错退出，避免把要求满分的课刷成不达标。

```bash
# 目标 88 分
python3 cx.py solve ... --score 88 --seed 2026 --out plan.json
# 或指定错题百分比
python3 cx.py solve ... --wrong 8 --out plan.json
```

### 控分算法

按**每题真实分值**（页面 `score{qid}` 字段）用 DP 挑一组最贴近目标的错题，
不是「平均分 × 题数」也不是贪心。

实测对比（10 题 ×3 分 + 5 题 ×6 分 = 60 分）：

| 目标 | 贪心（旧） | DP（现在） |
|---|---|---|
| 55 | 57.0（+2） | 54.0（-1） |
| 48 | 54.0（+6） | 48.0（0） |
| 40 | 45.0（+5） | 39.0（-1） |
| 30 | 42.0（+12） | 30.0（0） |

剩下的 ±1 分偏差是分值粒度决定的（只能扣 3 或 6 分，扣不出 5 分），
无法再消除。

`solve` 会打印预估得分，提交前可以先核对：

```
已解出 25 / 25   未解出 0   故意错 3
预估得分: 88.0 / 100.0
```

### 自定义禁止名单

同目录放 `no_control.json` 即可覆盖默认关键词：

```json
{"words": ["思想道德", "马克思主义", "大学物理"]}
```

---

## 本地题库

每次 `apply` 成功保存后，会自动把 `{题干: 答案}` 记进 `ans_bank.json`。
下次遇到相同题目会直接命中（`source: local`）。

```bash
python3 cx.py banksize   # 查看题库
```

---

## v4 修复摘要（2026-10-22）

v4 在 v3 基础上集中修复了下列问题：

1. **题单覆盖校验（P0）**：`fetch_all` 增加「解析数 / 总题数 / 是否提前终止」，
   `load_paper` 在解析数少于页面总题数时**直接报错中止**，防止含填空/主观题时
   静默丢题、生成残缺计划或交残缺卷；`apply` 额外校验计划 qid 覆盖全部题目。
2. **交卷状态判定（P1）**：answer URL 的 `status` 改用 `parse_qs` 解析（不再依赖参数顺序）；
   URL=5 但响应 `stuStatus=4` 时等 1 秒重查一次，仍不一致则明确报「状态不一致」。
3. **交卷表单 index（P1）**：改用页面真实页号，不再用 `len(qs)-1`，避免缺题时错位。
4. **login via 安全覆盖（P1）**：旧副本 + uid 不同 → 拒绝自动覆盖（要求 `--force`）；
   旧 cookies 有效但缺 `_uid` → 不覆盖；覆盖前备份 `cookies.json.bak.<时间戳>`；
   能读到源库时比较 mtime，proot 下用副本年龄（10 分钟）。
5. **写操作互斥锁（P2）**：`apply` / `redo` / `login via|browser|import|use`
   使用 `data/.cx.lock`；并发/快速连点返回 exit 9；浏览器登录只在保存阶段加锁。
6. **题型现状**：选择题 / 判断题（A/B 渲染）可用；填空、主观题不支持自动作答，
   v4 起 fail closed（明确报错，不再静默残缺）。

> **v5 / v6 文档修正（2026-10-22）**：v5 修正 Via 副本路径为 `data/tmp`、
> AGENTS 章节编号、`cx.py` 行数与文件结构树；v6 补正 `--force` 语义、
> 示例输出路径、`cookies.json.bak.<时间戳>` 备份说明与浏览器可选说明。
> 两个版本均未改代码（`cx.py` 与 v4 一致）。
> **2026-11-02 新增**：cx.select_pending_work()，用于同名待办优先未完成/最新 workId；仅新增函数，原有 CLI 与提交逻辑未改。

> **2026-11-02 交卷修复**：`commit_work` 在交卷前重新请求最后一题页面，使用最新的 `encWork/workRelationAnswerId` 等隐藏字段，避免部分账号 `stuStatus=5`。

> **注意事项**：`stuStatus=5` 通常是平台判定**成绩未达到及格线/答案存在错误**、要求重做，不是接口失败；界面会按“未达到及格线”提示。

> **2026-11-02 错题回填**：点击交卷后若平台返回未达到合格线，App 会先提示“成绩未达到合格线，请稍等…”，自动读取批阅页全部正确答案、填回题目并重新交卷；仍失败才显示原因。（按钮已移除，完全自动；旧版本手动按钮不再需要）

> **一键自动修正**：`apply --commit --yes --auto-fix` 在交卷返回未达到合格线时，自动读取批阅页正确答案、按选项文本填入并重新交卷一次。

> **历史作业列表**：`paper-name 课程名` 只给课程名时会列出该课程下全部历史/待办作业；再加上作业名才读取题目。App 学习通页同样行为。

> **历史作业选择**：App 只填课程名后会列出全部历史/待办作业，直接点选即可读取；脚本 `paper-name 课程名` 会显示编号菜单，直接输入序号，非交互环境用 `--pick 序号`。同名多份也全部列出，不再自动猜最新。

## 题库与缓存

- 本地题库按题目记录，`banksize` / App 题库页显示的是条数，不是作业数。
- 新记录会保存 `courseId/workId/courseName/workTitle`，App 题库页按作业卡片展开。
- 旧记录没有作业元数据时归入「历史题库（未分类）」。
- App AI 作答前先查本地题库：命中题直接填，未命中才请求 AI。
- App 端课程列表缓存 24 小时、待办缓存 30 秒，并并行刷新这两个接口；缓存只减少重复请求，第一次查询仍必须请求平台。
- App 题库卡片标题优先用作业名，并显示状态/剩余时间；未匹配到名称时显示「历史作业」。

## 学习通讨论命令（v13）

```bash
python3 cx.py discussions "思想道德与法治" --teacher 何健
python3 cx.py discussion "思想道德与法治" <topicId>
python3 cx.py discussion-reply "思想道德与法治" <topicId> --content "回复内容"
python3 cx.py discussion-reply "思想道德与法治" <topicId> --content "..." --dry
```

- `discussions` 读取课程讨论页，`--teacher` 只保留该老师/作者创建的话题。
- `discussion` 读取话题正文和回复。
- `discussion-reply` 回复话题；`--dry` 只预览。
- 只回复老师话题时，务必使用 `--teacher <老师姓名>` 过滤。

### 防重复回复（v13）

`discussion-detail` 会返回 `isUserReplied`；`discussion-reply` 发送前若检测到当前账号已回复该话题，默认拒绝：

```text
❌ 该讨论话题你已经回复过，不能重复发送
```

确实需要再发一条时加 `--force`。

### 查询页待办/讨论查询（v13）

学习通查询页的「待办/讨论查询」会同时返回：

- 课程列表
- 待办作业
- 课程讨论话题（含作者、日期）

讨论列表复用 `bbscircle` 接口；不会提交作业或回复。

讨论列表会通过 `discussion_status()` 直接读取话题详情判断是否已回复，避免为每个话题重复拉整页列表；查询页因此更快，同时保留已回复/未回复状态。


## 2026-11-11 v16
- 新增 `read_paper_for_app(s, course_id, class_id, work_id, enc_task)`：
  - 刷新待办并取最新 `enc_task`
  - `work_detail.url` 为 `/mooc2/work/view` 时直接读批阅页
  - 为 `/mooc2/work/dowork` 时按可作答读取，旧上下文失败自动重试
  - 4 页并行读活动页，返回 reviewOnly/activeHint


## App 集成（2026-11-16）

- App 的 AI 刷题作业列表直接调用脚本的 `fetch_all_pending` 读取学习通作业。
- 学习通讨论列表调用 `list_discussions`，回复状态调用 `discussion_status` 判断。
- 以上为 App bridge 侧集成，脚本命令和参数没有变化。

## 更多文档

| 文件 | 内容 |
|---|---|
| [docs/COMMANDS.md](docs/COMMANDS.md) | 全部命令、登录方式、交卷流程、控分 |
| [docs/API.md](docs/API.md) | 核心接口与作业状态判定 |
| [docs/PITFALLS.md](docs/PITFALLS.md) | 踩坑记录、题库与缓存 |
| [AGENTS.md](AGENTS.md) | 给 AI Agent 的调用手册 |
| [CHANGELOG.md](CHANGELOG.md) | 版本更新记录 |
