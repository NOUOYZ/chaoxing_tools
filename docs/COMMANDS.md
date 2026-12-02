# 命令与参数

> chaoxing_tools · 完整命令参考

[← 返回 README](../README.md) · [命令](COMMANDS.md) · [接口](API.md) · [踩坑](PITFALLS.md)

## 目录

- [登录 / Cookie](#登录-cookie)
- [完整流程（首答 → 拿答案 → 重做满分）](#完整流程首答-拿答案-重做满分)
- [参数速查](#参数速查)
- [控分功能](#控分功能)
- [本地题库](#本地题库)
- [学习通讨论命令（v13）](#学习通讨论命令v13)
- [App 集成（2026-11-16）](#app-集成2026-11-16)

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

```text
=== 从 Via 浏览器读取 cookie ===
  使用已复制的副本: .../data/tmp/via_ck.db
  从 Via 读到 70 个 chaoxing cookie（明文 70）
  关键 cookie: xxtenc, _uid, vc3, uf, p_auth_token
  验证: 已登录  uid=111111111  课程通道=1
✅ 已保存到 .../cookies.json
```

如果不加 `--force`：同账号且旧 cookie 有效时跳过覆盖；换号且来源新鲜时自动覆盖并归档旧号；
来源是旧副本时拒绝自动覆盖（详见下文「多账号：自动归档」的覆盖策略表）。

> [!WARNING]
> **Via 的 cookie 不会立刻落盘**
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

```text
uid          姓名         标签         cookie   保存时间
------------------------------------------------------------------------------
111111111    -          -          32       2026-10-21 13:05:16   ⚠️门户已掉线（API 仍可用），重登可恢复姓名
222222222    张三        新号测试       33       2026-10-21 13:05:16   ← 当前
```

目录结构：

```text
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

```text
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

```text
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

```text
第一章选择题
  状态: 已完成   分数: 100(批阅页累加)  可重做(剩10次)
```

原理：批阅页每题都写着 `，得<span class="font40"> 4 </span>分`，
把 25 题累加就是总分（实测 4 × 25 = 100，与 App 显示一致）。

注意两点：

- **未批阅/未提交的作业拿不到分数**，仍显示 `—`，这是正常的
- 详情页 URL 里没有 `answerId` 时无法定位批阅页，
  可以用 `--work-answer-id <id>` 手动指定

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

## 参数速查

以「示例课程A - 第一章选择题」为例：

```html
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

```text
已解出 25 / 25   未解出 0   故意错 3
预估得分: 88.0 / 100.0
```

### 自定义禁止名单

同目录放 `no_control.json` 即可覆盖默认关键词：

```json
{"words": ["思想道德", "马克思主义", "大学物理"]}
```

## 本地题库

每次 `apply` 成功保存后，会自动把 `{题干: 答案}` 记进 `ans_bank.json`。
下次遇到相同题目会直接命中（`source: local`）。

```bash
python3 cx.py banksize   # 查看题库
```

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

## App 集成（2026-11-16）

- App 的 AI 刷题作业列表直接调用脚本的 `fetch_all_pending` 读取学习通作业。
- 学习通讨论列表调用 `list_discussions`，回复状态调用 `discussion_status` 判断。
- 以上为 App bridge 侧集成，脚本命令和参数没有变化。
