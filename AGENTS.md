# AGENTS.md — 给 Agent 读的操作手册

本文件面向自动化 agent（Operit / Claude Code / 其他 harness）。
描述学习通作业工具的调用方式、作答策略、以及必须避开的坑。

> **版本：2026-11-29 v18** — 修复新版作业详情 resultNum 成绩节点读取；清理隐私示例与缓存文件。


---

## 一、环境
```text
工作目录：/sdcard/网课工具/学习通/chaoxing
入口：cx.py
依赖：python3 + requests + pycryptodome
```

### 依赖安装

只有两个第三方包，标准库之外无其他依赖：
```bash
pip install requests pycryptodome
```

| 包 | 版本 | 用途 |
|---|---|---|
| `requests` | >=2.28 | 所有 HTTP 请求、Session / cookie jar |
| `pycryptodome` | >=3.15 | `Crypto.Cipher.AES` + `Crypto.Util.Padding`，用于 `fanyalogin` 的账号密码加密（`cx.py: aes_enc`） |

> 注意是 **`pycryptodome`**，不是 `pycrypto`（后者已停止维护且在 Python 3.10+ 装不上）。

> 导入名是 `Crypto`，所以两者会冲突，环境里只能留 `pycryptodome`。

**验证安装是否完整：**

```bash
python3 -c "import requests, Crypto; from Crypto.Util.Padding import pad; print('deps OK')"
```

所有命令都在 `chaoxing` 目录下执行：

```bash
cd /sdcard/网课工具/学习通/chaoxing
```

---

## 二、登录（Cookie 获取）

所有命令都依赖 `cookies.json`。失效时用 `cx.py login` 重新获取。

### 安卓 / Operit：两步走

**proot 里读不到 `/data/data`，必须先用带 root 的 shell 复制出来。**

```bash
# 第 1 步：在有 root 的 shell 里执行
mkdir -p "/sdcard/网课工具/学习通/chaoxing/data/tmp"
cp /data/data/mark.via/app_webview/Default/Cookies \
   "/sdcard/网课工具/学习通/chaoxing/data/tmp/via_ck.db"
chmod 666 "/sdcard/网课工具/学习通/chaoxing/data/tmp/via_ck.db"
```

```bash
# 第 2 步：在 proot 终端里执行
cd /sdcard/网课工具/学习通/chaoxing
python3 cx.py login via --force
```

成功输出：

```text
  从 Via 读到 72 个 chaoxing cookie（明文 72）
  关键 cookie: xxtenc, _uid, vc3, uf, p_auth_token
  验证: 已登录  uid=111111111
✅ 已保存到 .../cookies.json
```

**注意**：
- Via 里必须已登录学习通，否则读不到关键 cookie
- 不加 `--force` 时：同账号且旧 cookie 有效 → 不覆盖；换号且来源新鲜 → 自动覆盖并归档旧号；
  来源是旧副本 → 拒绝自动覆盖（需 `--force`）
- 读到的应该是 70+ 个 cookie / 27 个域名，只有几个说明不对劲

### 电脑：拉起浏览器

```bash
python3 cx.py login browser            # 默认等 180 秒
python3 cx.py login browser --timeout 300
```

流程：
1. 脚本找 Edge / Chrome（Win / Linux / macOS 都支持）
2. 用**临时 profile** 启动，带 `--remote-debugging-port` 和
   `--remote-allow-origins=*`
3. 自动打开学习通登录页
4. 用户登录
5. 脚本每秒轮询 CDP `Network.getAllCookies`
6. 拿到关键 cookie → 验证 → 保存 → 自动归档账号 → 关浏览器 → 删临时 profile

**为什么不用读 Cookies 数据库**：Edge/Chrome 的 cookie 是
AES-GCM + DPAPI + App-Bound Encryption 加密的，解密麻烦且易失效。
CDP 直接拿明文，还不会动用户的真实 profile。

#### 三个必须做对的细节（少一个就跑不通）

| 细节 | 不做会怎样 |
|---|---|
| 加 `--remote-allow-origins=*` | Chrome/Edge **111+** 的 WebSocket 握手直接 403，看似端口起来了但读不到 cookie |
| 用 `/json/list` 挑 `type=="page"` 的 ws | `/json/version` 给的是**浏览器级**目标，`Network.getAllCookies` 在它上面未必可用 |
| 关浏览器时 `wait()` 后再删目录 | Windows 上 `terminate()` 不等到进程退出，`rmtree` 会因文件占用失败 |

### 手动导入

```bash
python3 cx.py login import --file ck.txt
python3 cx.py login import          # 粘贴后 Ctrl-D
```

导入成功后同样自动归档（旧号先归档，换号不丢）。

### 检查

```bash
python3 cx.py login check     # 有效/失效
python3 cx.py login whoami    # puid
```

关键 cookie（至少要有）：`xxtenc` `_uid` `vc3` `uf` `p_auth_token`

---

## 三、命令清单

```html
python3 cx.py list
python3 cx.py inbox    [--course-id <cid>] [--no-detail] [--scores] [--work-answer-id <id>]
python3 cx.py paper    <courseId> <workId> [enc_task] --class-id <classId> --user-id <uid>
python3 cx.py paper-name <课程名> [作业名] [--pick <序号>] [--user-id <uid>] [--out <file>]


python3 cx.py status   <courseId> <workId> [enc_task] --class-id <classId> [--cpi <cpi>]
python3 cx.py std      <courseId> <workId> [enc_task] --class-id <classId> --work-answer-id <waid> --user-id <uid>
python3 cx.py plan     <courseId> <workId> [enc_task] --class-id <classId> [--work-answer-id <waid>]
python3 cx.py prompt   <courseId> <workId> [enc_task] --class-id <classId> --user-id <uid>
python3 cx.py solve    <courseId> <workId> [enc_task] --class-id <classId> --answers <file> --out <file>
python3 cx.py apply    <courseId> <workId> [enc_task] --class-id <classId> --plan <file> [--commit --yes] [--auto-fix]
python3 cx.py banksize
python3 cx.py redo     <courseId> <workId> [enc_task] --class-id <classId> [--cpi <cpi>] [--yes]
```

> `paper-name` 只查**学习通**待办；智慧树/Hike 课程（如高等数学）请用 `hike.py`，不要用本命令。


`[enc_task]` 是**可选**的：不给时会从作业详情页自动提取。
只有 `std` 因为要读批阅页，才建议显式给。

`<uid>` = 用户 puid，可从 `list` 输出或 cookie 里的 `_uid` 得到。
`<cpi>` = 班级 cpi，**不给会自动查**（`get_cpi()` 从 backclazzdata 取）。

### `inbox` —— 历史作业总览

不给任何参数就扫描所有课程，输出每份作业的：

```html
第一章选择题
  课程: 示例课程A
  状态: 已完成   分数: 100  可重做(剩9次)
  workId=300000003  classId=200000002  cpi=<cpi>
  enc_task=abcdef0123456789abcdef0123456789
```

结果同时存到 `inbox.json`。这是「看所有作业做没做完、多少分」的正确入口。

#### 分数从哪来：`--scores`（默认关闭）

**作业列表接口本身不返回分数。**
`mooc1-api.chaoxing.com/mooc-ans/work/stu-work` 解析出来只有：

```json
['第一章选择题', '已完成', '《（智慧课程）...》', '剩余98小时22分钟']
```

详情页 `mooc2/work/view` 也没有成绩区块（那里只有 `redoTimes` 脚本）。
唯一有分数的地方是**批阅页**，每题写着：

```html

<span role="option">，得<span class="font40"> 4 </span>分</span>

```

25 题累加 = 100，和 App 显示一致。所以：

```bash
python3 cx.py inbox            # 快，分数显示 —
python3 cx.py inbox --scores   # 慢（每份多 1 次请求），显示 100(批阅页累加)
```

实现见 `review_score()`，返回 `(score, {'got':..,'n':..,'per':[..]})`。
`answerId` 从详情页 URL 的 `?answerId=` 里取；取不到可用
`--work-answer-id` 手动指定。未批阅的作业返回 `None` → 显示 `—`。

> 为什么不走收件箱通知接口：`notice.chaoxing.com/apis/notice/*` 和
> `specie.chaoxing.com/apis/notice/getNotice` 都要求 `_c_0_` / `token` /
> `inf_enc` 签名，参数每次随机，伪造不出来。而作业列表接口
> `mooc-ans/work/stu-work` 不需要签名，返回的 `<li data="...">` 里就带
> `taskrefId` 和 `enc_task`，再配合 `work_detail()` 就能拿到分数和状态。
> 效果等价，且稳定得多。

---

## 四、首次答题流程（agent 自己答）

当作业**从未提交过**，`std` 和 `plan` 用不了（没有批阅数据）。
此时走这条路：

### 1. 找作业

```bash
python3 cx.py list
```

输出示例：

```text
=== 课程（1 门）===
  示例课程A   cid=100000001 clz=200000002
=== 待办作业 ===
    [未交] 第一章选择题  workId=300000003  enc=ae6b45093fc7...
```

记下 `cid` / `clz` / `workId` / `enc`（注意这是 `enc_task`）。

### 2. 导出题目

```bash
python3 cx.py prompt 100000001 300000003 abcdef0123456789abcdef0123456789 \
    --class-id 200000002 --user-id 111111111 --out prompt.json
```

### 3. 读 prompt.json，逐题作答

格式：

```json
[
 {
  "no": 1,
  "qid": "<questionId>",
  "type": "1. 单选题",
  "multi": false,
  "stem": "中国共产党从成立之日起，就确立了( )的远大理想...",
  "options": [
   {"choice": "A", "text": "A.社会主义"},
   {"choice": "B", "text": "B.共产主义已选择"},
   {"choice": "C", "text": "C.中国特色社会主义"},
   {"choice": "D", "text": "D.资本主义"}
  ],
  "bank_hit": "B"
 }
]
```

**作答要求**：

- `bank_hit` 非空 = 本地题库已有答案，可直接参考
- 若 `bank_hit` 为空，**agent 需要自己搜题或凭知识判断**
- 答案文件格式：`{题干原文: 答案文本}`，例如：

```json
{
  "中国共产党从成立之日起，就确立了( )的远大理想，始终团结带领中国人民朝着这个伟大理想前行。": "共产主义",
  "（），需要我们全面、准确、科学地认识马克思主义": "马克思主义是不断发展的开放理论，始终站在时代前沿;马克思主义是实践的理论;马克思主义是人民的理论;马克思主义是科学的理论"
}
```

**关键规则**：

- **值必须是选项文本，不是字母**
- 多选题用 `;` 分隔多个选项文本
- 文本要和页面选项里的内容一致（可省略开头的 `A.` 前缀）
- `bank_hit` 已按**当前页面的选项顺序**映射成字母；`bank_hit_texts` 是题库里的答案文本（最权威）；
  `bank_hit_risk=true` 表示该条字母不可信（题库只有旧字母/文本对不上），请按文本核对或继续搜题

### 4. 搜索建议（给 agent）

遇到不认识的题：

```text
搜索 query = 题干 + 空格 + 选项关键词
例如："中国共产党从成立之日起 远大理想 共产主义"
```

**搜索结果处理注意**：

- 百度题库返回的字母对应**原题库顺序**，和当前试卷顺序不同
- 必须把搜索结果里的**答案文本**，去匹配当前 `prompt.json` 里的 `options[].text`
- 若选项集合与本卷不一致（多/少选项），**标记未解出，不要瞎猜**

### 5. 生成计划

```bash
python3 cx.py solve 100000001 300000003 \
    --class-id 200000002 --user-id 111111111 \
    --answers answers.json --out plan.json
```

检查输出：

```text
已解出 25 / 25   未解出 0   故意错 0
来源: {'local-text': 25}
```

来源含义：

| source | 含义 | 可信度 |
|---|---|---|
| `std-text` | 批阅页答案文本 | 最高 |
| `local-text` | 本地题库答案文本 | 高 |
| `local-letter` | 本地题库仅字母 | 低，选项乱序可能错 |
| `ai` | 你提供的答案文件 | 看内容 |

**若 `未解出 > 0`，必须先补齐答案再提交。**
**若来源多为 `local-letter`，建议先人工核对一遍。**

### 6. 先保存，核对，再交卷

```bash
# 只保存
python3 cx.py apply 100000001 300000003 \
    --class-id 200000002 --user-id 111111111 --plan plan.json
```

然后**回读验证**（必做）：

```bash
python3 cx.py paper 100000001 300000003 \
    --class-id 200000002 --user-id 111111111
```

看每题 `*` 标记是否和预期一致。全部正确后再交卷：

```bash
python3 cx.py apply 100000001 300000003 --class-id 200000002 \
    --plan plan.json --commit --yes
```

成功后 `apply` 会把作答（含选项文本）回写本地题库，下次同题更省事。

---

## 五、满分流程（已提交过，要刷满分）

当作业已经提交过一次（状态为「待重做」或「已完成」），最优路径是：

### 1. 读标准答案

```bash
python3 cx.py std 100000001 300000003 \
    --class-id 200000002 --work-answer-id <workAnswerId> --user-id 111111111
```

输出：

```text
题数: 25   对: 15   错: 10
错题号: [16, 17, 18, 19, 20, 21, 22, 23, 24, 25]
 1 [对] 正确=A      我的=A      共产主义
16 [错] 正确=BCD    我的=(空)   多样性 | 执着性 | 支撑性
```

`times` 自动取最新记录，不用手动指定。`enc_task` 也可省略。

### 2. 申请重做

```bash
# 预览（不加 --yes 只打印将要做什么）
python3 cx.py redo 100000001 300000003 --class-id 200000002

# 执行
python3 cx.py redo 100000001 300000003 --class-id 200000002 --yes
```

成功返回：

```json
{"msg":"success!","status":1}
```

`workAnswerId` 会自动从详情页取，`cpi` 也会自动查，**都不用手填**。

成功后作业立刻变成「未提交」，可以重新作答。

> 若返回 `{"msg":"重做失败","status":0}`，先检查是不是 `cpi` 没带上
> （早期版本有这个 bug，现已修）。详见「坑 6.5」。

### 3. 生成全对计划

```bash
python3 cx.py plan 100000001 300000003 --class-id 200000002
```

`plan` 会做**文本匹配**，自动把答案文本换成本次试卷的选项字母。
答案来源优先级：

1. 批阅页 `std` 的答案文本（最权威，需传 `--work-answer-id`）
2. 本地题库的答案文本
3. 本地题库的字母（低置信度）

会打印用了哪个来源：

```text
答案来源: 本地题库（批阅页无数据，作业可能未提交过）
已生成 plan.json：25/25 题
```

**若有未解决项（unresolved 非空），必须停下来报告，不要提交。**

### 4. 保存 → 回读 → 交卷

```bash
# 4.1 只保存
python3 cx.py apply 100000001 300000003 --class-id 200000002 --plan plan.json

# 4.2 回读验证（关键！不要跳过）
python3 cx.py paper 100000001 300000003 --class-id 200000002
#   逐题核对「选中」是否等于计划，空题 0 / 不一致 0 才继续

# 4.3 交卷
python3 cx.py apply 100000001 300000003 --class-id 200000002 \
    --plan plan.json --commit --yes

# 4.4 查结果
python3 cx.py inbox
```

`apply` 成功后会**自动把作答（含选项文本）回写本地题库**，
控分时故意答错的题不会被写入。

---

## 六、必须避开的坑

### 坑 1：选项乱序（最容易翻车）

`randomOptions = true`，同一题每次打开选项顺序都不同。

```text
❌ 批阅页说"正确答案 A" → 直接提交 A
✅ 批阅页说"共产主义" → 在当前页面找"共产主义" → 是 B → 提交 B
```

**永远用文本，不要用字母。**

### 坑 2：多选题的格式

```text
❌ "B,C,D"    ← 服务端当成无效，判 0 分
✅ "BCD"
```

单选题 `"A"` 不受影响，所以**只测单选题发现不了这个 bug**。

### 坑 3：接口会假成功

`doNormalHomeWorkSubmit` 返回：

```json
{"status": true, "msg": "success！", "stuStatus": 5}
```

但答案可能**根本没写入**。

**唯一可信的验证方式**：

1. `paper` 回读答题页，看每题选中项
2. `list` 看作业列表状态是否变成「已完成」

### 坑 4：`stuStatus=5` 不是成功

它对应 `I18N_WORK.backdohereV2`，意思是**允许重做**，不代表交卷成功。

### 坑 5：`enc_task` ≠ `enc`

| 值 | 用途 |
|---|---|
| `enc_task`（如 `ae6b4509...`） | 作业列表、`mtaskmsgspecial` |
| `enc`（如 `74ec4a97...`） | 答题页 `doHomeWork` |

`enc` 可以从作业详情页 JS 的 `jump()` / `gotodo()` 函数里提取，`enc_task` 从 `list` 拿。

### 坑 6：政治类课程不要控分（已代码层硬拦）

某些课程**要求全对才能通过**，故意错题会导致状态卡在「待重做」。

现在 `cx.py solve` 会**自动拒绝**：课程名命中 `NO_CONTROL_WORDS`
（思想道德 / 马克思主义 / 近代史 / 现代史 / 党史 / 毛泽东 / 习近平 /
形势与政策 / 中国特色社会主义 / 政治 / 法治 / 思政）时，
传 `--score` / `--wrong` 直接报错退出：

```text
❌ 该课程是政治类（示例课程A），禁止控分。
   命中关键词: 思想道德、法治
```

**不要再试图绕过这个限制**。要改名单就放 `no_control.json`，
但政治课要求满分是平台规则，绕过只会把分数刷坏。

### 坑 6.4：控分要按真实分值，不能用平均分

早期实现用 `total_score / 题目数` 当每题分值，在**不等分试卷**
（如 3 分单选 + 6 分多选）上会算错；后来改成贪心挑大分题，
偏差更大——想扣 5 分却扣掉 6 分，目标 30 分实际考出 42 分。

现在用 DP 按每题真实 `score{qid}` 挑最接近目标的组合：

| 目标 | 贪心偏差 | DP 偏差 |
|---|---|---|
| 55 | +2 | -1 |
| 48 | +6 | 0 |
| 30 | +12 | 0 |

剩下的 ±1 分是分值粒度决定，无法消除。

`solve` 会打印 `预估得分: 88.0 / 100.0`，提交前先核对。

### 坑 6.5：`redo` 不带 `cpi` 一定失败（走过大弯路）

`GET /work/phone/redo` 的参数**必须**是 5 个：

```text
courseId, classId, cpi, workId, workAnswerId
```

少 `cpi` 时无论怎么试其它参数组合，一律返回：

```json
{"msg":"重做失败","status":0}
```

我当初试了 `status`/`cpi`/`enc`/`userId` 等 6 种组合全都失败，误判成
「纯 cookie 调不通、必须人工去 App 点重做」。**实际上只差 `cpi`**。

带对 `cpi` 之后：

```json
{"msg":"success!","status":1}
```

而且重做**会立刻生效**——作业从「已完成」变成「未提交」，
答题页可以重新进入，`redoTimes` 减 1（10 → 9）。

`cpi` 用 `get_cpi(s, course_id)` 从 `backclazzdata` 自动取，
`cx.py redo` 已自动处理，一般不用手动传。

### 坑 6.6：`redo` 之后成绩不会清零

重做只是把作业重新打开、允许再答一遍，**最终成绩仍保留上一次提交的分数**。
实测：重做后 `status` 显示「未提交」，但详情页「最终成绩」仍是 `100 分`。
所以 `redo` 本身是安全的，不必担心一重做就变 0 分。

### 坑 7：交卷后部分题报"作业已完成，无法提交"

这是**正常的**——前面几题交完作业就锁定了。此时去查作业状态，大概率已经是「已完成」。

### 坑 8：不能用 `i.chaoxing.com/base` 判断登录态

即使是**完全有效**的登录 cookie，请求这个地址也会 302 到
`passport2.chaoxing.com/logout.html`，看起来像"被登出"，极易误判 cookie 失效。

**正确做法**：打业务 API

```text
GET https://mooc1-api.chaoxing.com/mycourse/backclazzdata?view=json&rss=1
```

返回 `{"result":1, "channelList":[...]}` 才算真登录。`cx.py login` 的
`check` / `whoami` 已按此实现。

### 坑 9：Via 的 cookie 不会立刻落盘

Chromium 内核浏览器（Via、Chrome）的 cookie 存在内存里，要等**页面失焦 /
切后台 / 关闭浏览器**才写入 `Cookies` 数据库。

所以登录完立刻去读数据库，读到的是旧数据。判断方法：

```bash
stat -c '%y' /data/data/mark.via/app_webview/Default/Cookies
```

如果这个时间没有更新到刚才登录的时间点，就让用户**按 Home 键把 Via 切到后台**，
等几秒再复制。用户不需要重新登录。

### 坑 10：空页面会产出「幽灵题」

`doHomeWork` 在作业已交 / 参数不对时会返回空页。早期 `fetch_all` 无条件
`out.append(q)`，于是塞进一堆 `qid` 为空、无选项的假题（实测「导论」
返回过 301 个空题），一路带进 plan。

现在 `fetch_all` 只在 **qid 和 options 都存在**时才收，连续 3 次解析失败就停。

### 坑 11：同一段逻辑写在两个文件里，改一处漏一处

`cx.py login` 修好「不能用 `i.chaoxing.com/base` 判断登录」之后，
`cx.py` 里那份 `logged_in()` 还是旧写法，仍在误判。

后果比想象严重：`ensure_session()` 会以为没登录 → 去走账号密码登录 →
但你是 cookie 登录、没存密码 → **直接抛异常**。

**改这类逻辑时，一定要全局 grep 一遍同名函数，别只看报错的那个文件。**

### 坑 12：`apply` 报的「回写题库 N 条」不是真的条数

控分时故意答错的题不入库，但提示语把「保存成功数」当成回写数。
现在分两行报清楚：实际回写几条、几条故意错的未入库。

### 坑 13：`options[].text` 曾是脏的（「A.社会主义已选择」）

页面 `aria-label="选项..."` 的原文带字母前缀，当前勾选项还带「已选择」。
早期 `parse_question` 原样存进 `options[].text`，导致：

- `prompt.json` 里导出的是 `"B.共产主义已选择"`，**AI 读了可能被「已选择」误导**
- 题库 `texts` 存进去也是脏的（实测 25 条全是）
- `paper` 得手动切 `text[2:]`，遇到「A股市场」这种正文会误切

现在 `parse_question` 用 `_mk_option()` 在**源头**清洗：

```python
{"choice": "B", "text": "共产主义", "raw_text": "B.共产主义已选择"}
```

**写新代码时的约定**：用 `o["text"]`，不要自己去字母前缀；
需要看页面原文才用 `o["raw_text"]`。


### 坑 14：首次答题时 `selected` 会被解析成「全选」（A,B,C,D）

**这是「未作答」专属的坑，已交过卷的作业看不出来。**

页面里每个选项的 span 都是：

```html
<span data="answer404837233" class="choose check" aria-label="选项A.无私奉献" orichoice="A">
<span data="answer404837233" class="choose check" aria-label="选项B.刻苦钻研" orichoice="B">
```

真正被选中的选项才有第三个 class：

```html
<span data="answer404837232" class="choose check checked" aria-label="选项B.实践已选择" orichoice="B">
```

旧代码有两个致命写法：

```python
# ① 用 \b(check|checked|...)\b 判断 —— check 在每个选项上都有，全部命中
if re.search(r'\b(check|checked|cur|active|selected)\b', cls): ...
# ② 兜底用 orichoice —— 它在每个选项上都有，未作答时直接把全选项算成已选
if not checked:
    checked = re.findall(r'orichoice="([A-Z])"[^>]*>', html)
```

结果：一份从没做过的 25 题作业，**23 题 `selected` 变成 `A,B,C,D`**，
只有 2 题因为隐藏 input 有 `value="B"` 才正确。

正确做法：

1. **优先读隐藏 input 的 `value`**（`name="answer{qid}"` / `answers{qid}`），
   这是唯一可信来源；`value=""` 就代表未作答。
2. `value` 为空时才看 class，且**必须**匹配 `checked`，
   `check` 单独出现不算选中。
3. **不要用 `orichoice` 兜底**。

### 坑 15：首次答题时 `std` 读不到标准答案，但会返回「25 行全错」

未交卷时批阅页里 `rightAnswerContent` 出现 **0 次**，`std_answers` 却仍返回
25 条 `{'letters': [], 'mine': [], 'ok': None}`。旧的 `cmd_std` 用
`flag = "对" if v["ok"] else "错"` 输出，把 `None` 当成了「错」，
于是打印 **25 行 `[错] 正确=(空)`**，极易被误读成「全部答错」。

现在：

- `std` 先数「有 letters 的题」，为 0 就直接报
  「批阅页没有任何标准答案（作业尚未交卷/未批阅）」并返回 1
- `ok` 三态输出：`对` / `错` / `?`
- `plan` 也按「有没有真答案」判空，不再误报「来源=批阅页」

### 坑 16：`apply` 之后作业会自动变成「已完成」

实测「第一章选择题」25 题**全部保存成功后，服务端直接交卷**：
`inbox` 立刻显示 `已完成`，`status` 里 `score` 为 `None`（老师还没批阅）。
此时 answer URL 会带上 `status=1`。

再跑 `apply` 会逐题返回「作业已完成，无法提交」，白跑 25 次请求。
所以 `cmd_apply` 现在**开头就检查 `status=1`**，直接拦下并提示去 `redo`。

判断一份作业能不能加答案：**看 answer URL 有没有 `status=1`**，
不要只看 `inbox` 的「已完成」字样。

### 坑 17：`enc_task` 会过期，报「已过时效，不能操作!」

已过截止时间的作业，详情页只给 `preview` 链接（只读），
`can_redo=False`，强行请求 `doHomeWork` 会返回「信息提示 / 已过时效，不能操作!」，
且 answer URL 里**没有 `workAnswerId`**。

旧代码只说 `URL 缺参数: {...一大串}`，看不出原因。现在会探测一次页面并直说：

```text
❌ 无法进入答题页：平台提示「已过时效，不能操作!」——多半是这份作业已过截止时间，或作答窗口未开放
   该作业当前只能查看详情，不能作答。请确认是否已过截止时间。
```

`paper` / `prompt` 遇到空答题页会先自动改读“作业详情”页；详情页能解析出题目时
返回带 `review_only=True` 的只读题目（可看题，不能交卷）。`apply` 遇到这种题会拒绝写入。
只有详情页也解析不出题目时，才会明确报平台提示（不再静默输出「题目数: 0」并成功退出）。

排查顺序：先看作业详情里的「作答时间」区间，再看 `can_redo`。

### 坑 18：服务端存的多选答案不带逗号

`apply` 保存后回读，多选题 `selected` 是 **`AB`** 而不是 `A,B`
（单选的 `B` 看不出来）。任何拿回读值做比对的地方都要先规范化：

```python
def norm(x):
    return sorted(re.sub(r'[^A-Z]', '', x))
```

`save_learned` 里已经这样处理过，别另写一份 `split(',')`。

### 坑 19：多账号 cookie 会被覆盖（已改为自动归档）

`cx.py login via` / `browser` / `import` 现在每次都会：

- 覆盖前把**旧** `cookies.json` 归档到 `cookies/accounts/<uid>.json`
- 保存后把**新**号也归档一份
- **自动取真实姓名**一并写入索引
- 更新 `cookies/accounts/index.json`（姓名 / 标签 / 时间 / cookie 数）

相关命令：

```bash
python3 cx.py login accounts          # 列出所有账号，带姓名，「← 当前」标现在的
python3 cx.py login accounts --no-name  # 不联网，只看索引已有信息
python3 cx.py login use 张三         # 按姓名切（推荐）
python3 cx.py login use 111111111     # 按 uid 切
```

### 坑 20：取姓名必须用 PC 的 UA

姓名在 `https://i.chaoxing.com/base` 里：

```html
<h3 aria-label="账号：张三" tabindex="0">张三</h3>
```

**同一个 cookie，换个 UA 就是两个页面**：

| UA | 返回大小 | 有用户信息区 |
|---|---|---|
| Android（`login.UA`） | ~14 KB | ❌ 精简移动版 |
| Windows Chrome（`UA_DESKTOP`） | ~84 KB | ✅ 完整版 |

`fetch_realname()` 里因此**硬编码 PC UA** 单独发这个请求，
不要图省事直接用 session 的默认 UA —— 那样永远取不到姓名。

解析优先用 `aria-label="账号：xxx"`，兜底才用
`<li class="user">` 里的 `<h3>`。两条路径都要排除「登录」字样，
否则未登录页会返回「用户登录」被当成姓名。

### 坑 24：`source` 必须传 `"1"`，照抄页面值 `"0"` 会全线失败

**这是目前最坑的一个。** 页面表单里写的是：

```html

<input type="hidden" name="source" value="0" />

```

照抄它去提交，服务端对**每一题**都回：

```json
{"msg": "无效的作答记录", "status": false}
```

改成 `"1"` 立刻通过：

```json
{"msg": "success！", "answerId": <answerId>, "stuStatus": 0, "status": true}
```

排查时我把下面这些都试遍了，全部无效（说明不是它们的问题）：

- 表单字段逐项核对 → 与页面完全一致，照抄也不行
- `workRelationAnswerId` → 确实属于本人，批阅页能打开 25 题
- `enc` / `encWork` → 多次请求值稳定，不是一次性的
- `index` 传 `0` 和 `1` → 都失败
- 补 `Origin` / `Referer` / `ut=s` → 都失败
- `GET` 代替 `POST` → 直接返回 HTML，不是接口

**现在已经锁死在 `build_form()` 里**：
```python
form["source"] = "1"     # 无条件覆盖，不 setdefault
```
> 为什么之前跑成功过：张三那两份作业当时走的路径不同，
> 没触发这条校验。**新号 + 全新未作答的作业**才会踩到。

### 坑 25：交卷不能逐题发 `tempSave=false`

`doNormalHomeWorkSubmit` 带 `tempSave=false` 时，**服务端收到第一个请求就直接交卷**，
后面 24 个请求全部返回「作业已完成，无法提交」。

旧版 `apply --commit` 是逐题循环 25 次，于是：

- 白打 24 个请求（慢）
- 输出 24 行「第 N 题失败：作业已完成」，看起来像出了大问题
- 实际答案是**上一轮 `tempSave=true` 时就已经写好的**

现在流程改成两段：

```text
apply（不加 --commit）  → 25 题 tempSave=true 全部保存
apply --commit          → 重新保存一遍 + 最后单独发一次交卷
```

`apply --commit` 内部：

1. 先把所有题用 `tempSave=true` 保存（保证答案齐全）
2. **有任何一题保存失败就不交卷**，避免交上去是残缺卷
3. 全部成功才调 `commit_work()`，**只发 1 个请求**

`commit_work()` 的幂等处理：「作业已完成，无法提交」也算成功
（说明之前已经交上了）。

### 坑 22：`stu-work` 是「全部待办」，不按课程过滤

`mooc1-api.chaoxing.com/mooc-ans/work/stu-work` 看着像「某门课的作业列表」，
其实**完全忽略 `courseId`**：

| 请求 | 返回 |
|---|---|
| `?courseId=500000005&classId=157769777`（C#课） | 2 条（思修的） |
| `?courseId=100000001&classId=200000002`（思修课） | 同样 2 条 |
| `?courseId=999999999&classId=888888888`（假的） | 还是同样 2 条 |
| 不带任何参数 | 还是 2 条 |

后果：旧 `cx.py list` 对 7 门课循环请求，**每门课都显示同样的 2 份作业**，
看起来像「7 门课各有 2 份作业」，完全是误导。

正确做法 —— 每条作业的归属只能从它自己的 `data` URL 里读：

```html
<li data=".../mtaskmsgspecial?taskrefId=300000003&courseId=100000001&clazzId=200000002&...">
```

所以：

- `parse_work_list` 现在会额外解析 `courseId` / `classId`
- 新增 `fetch_all_pending(s)`：**只请求一次**，拿全部待办
- `list` / `inbox` 按每条作业自带的 `courseId` 归位到对应课程

### 坑 23：`backclazzdata` 的 `key` 是 classId，不是 courseId

`get_cpi()` 原来拿 `courseId` 去比对 `channelList[].key`，而实测返回是：

```text
key=157769777 cpi=400000004 courseid=None
key=200000002 cpi=400000004 courseid=None      <- 200000002 是 classId
```

`courseid` 字段直接是 `None`，所以按 courseId 永远匹配不上。

之前没暴露，是因为老代码有个退路：**只有一门课时直接返回唯一的 cpi**。
单门课账号（如「示例课程A」）碰巧能用；换到 7 门课的账号上立刻返回 `None`，
`inbox` 里就显示 `cpi=None`，后续详情页、redo 全都会连锁失败。

现在 `get_cpi(s, course_id, class_id=...)` **优先按 classId 匹配**，
所有调用点（`list` / `inbox` / `status` / `redo` / `_latest_times`）都传了 classId。

### 坑 21：门户掉线 ≠ cookie 失效

实测遇到过一个号（uid `111111111`）：

- `mooc1-api` 业务接口 **全部正常** —— 刷课、作业、批阅页都能用
- 但 `i.chaoxing.com` 门户 **已掉线** —— 访问返回「用户登录」页

也就是说 `check_login()` 返回 `True`，但姓名取不到、门户页面打不开。
这两个状态必须分开看，`probe_account()` 就是干这个的：

```python
{"api": True, "portal": False, "msg": "已登录 ...", "realname": ""}
```

`cx.py login accounts` 会把这种号标成：

```text
⚠️门户已掉线（API 仍可用），重登可恢复姓名
```

**不要**因为取不到姓名就判定 cookie 报废 —— 业务照常能跑。
想要姓名，让用户在 Via 里重新登录一次即可恢复姓名。

### 坑（最严重）：交卷返回 `stuStatus=5` 是假成功，作业根本没交

**这是本工具历史上最严重的一个 bug，2026-10-22 实际踩过：作业显示「已完成」前，
用户看到的是「待重做」，而脚本已报「✅ 交卷成功」。**

#### 现象

```text
保存成功 25 / 失败 0
正在交卷…
✅ 交卷成功  服务端返回: {'msg': 'success！', 'answerId': <answerId>,
                          'stuStatus': 5, 'status': True}
```

返回体里 `status: True`、`msg: 'success！'`、还给了 `answerId`。
**但作业并没有交上去**：平台列表显示「待重做」，`answer URL` 里 `status=5`。

#### 怎么判断真假

平台页面 JS（`doHomeWork` 的提交回调）写得很直白：

```javascript
if (response.stuStatus == 5) {
    // 弹「返回重做」→ 重新打开答题页让你继续做题
} else {
    // 「提交成功」→ 退出
}
```

| 判据 | 真交卷 | 假成功 |
|---|---|---|
| 返回体 `stuStatus` | **4** | 5 |
| `answer URL` 的 `status` | **1** | 5 |
| 作业列表 | 已完成 | 待重做（带剩余时间） |

**`status: True` 和 `success！` 在假成功时同样出现，完全不可信。**

#### 根因

旧 `commit_work` 拿**第 1 题的页面字段当骨架、答案传空字符串**去提交：

```python
q = qs[0]
val = ""
form = build_form(q["fields"], {q["qid"]: val}, ...)
form["tempSave"] = "false"
```

官方页面是 `$('#submitTest').serialize()`，提交的是**当前页的完整表单**
（含该题真实答案、`encWork`、`workRelationAnswerId` 等）。字段不全就是 `stuStatus=5`。

#### 现在怎么做

```python
last = qs[-1]                      # 用最后一题页面的完整 fields
val = answers.get(last["qid"], "") # 该题的真实答案
form = build_form(last["fields"], {last["qid"]: val}, ...)
form["tempSave"] = "false"
```

并且**交卷后自己回查 `answer URL`**，只有 `status=1` 才返回成功；
否则返回失败并说明原因。`stuStatus` 仅作兜底判据。

回查失败且响应里**没有 `stuStatus`** 时，返回的 `msg` 是
「交卷结果无法确认（answer URL 回查失败，且响应里没有 stuStatus）」——
**不会再原样返回服务端的 `success！`**，避免调用方误报成功。
（这一条 2026-10-22 补修：原先最后一行是 `return False, r`，
r 里的 `msg='success！'` 会一路传到 `cmd_apply` 的打印里，看着像成功。）

#### 给 agent 的死规矩

> **`apply --commit` 报告成功后，必须再做一次外部验证才能相信：**
> 1. `cx.py list` 看作业状态是否变成「已完成」
> 2. 直接查 `answer URL` 的 `status` 是否为 `1`
>
> **只看脚本输出、只看批阅页有分数，都不算数。**
> 批阅页能显示分数只说明「答案保存了」，不代表「卷交了」。

#### v4 补强（状态判定）

- `answer URL` 的 `status` 改用 `urllib.parse.parse_qs` 解析，不再依赖参数顺序
  （旧正则 `[?&]status=` 在 status 是第一个参数时会漏判）；
- 如果 URL 仍 `status=5` 但响应 `stuStatus=4`，自动等 1 秒重查一次：
  仍不一致则报「交卷状态不一致，请用 list / status 人工确认」，不再直接判失败；
- 交卷表单的 `index` 改用页面进度条给出的真实页号，不再用 `len(qs)-1`
  （混入未支持题型导致缺题时，`len-1` 会错位、可能再次触发 stuStatus=5）。

### 坑：`login via` 可能读到**上一个账号**的 cookie

**2026-10-22 实际踩过**：用户刚在 Via 登录新号，`login via` 读出来的还是旧号，
重跑一次复制才正常。当时误以为「读完了没刷新」，其实是代码没做任何提示。

#### 为什么会这样

Ubuntu 终端是 proot 环境，**看不到 `/data/data`**：

```python
os.path.exists('/data/data/mark.via/app_webview/Default/Cookies')  # → False
```

所以 `via_cookies()` 必然退化为读副本 `data/tmp/via_ck.db`。
这个副本**只有重新复制才会更新**；如果它是上次复制的，里面就是**上一个账号**。

更隐蔽的是：同 uid、不加 `--force` 且旧 `cookies.json` 还有效时会输出
「当前 cookies.json 仍然有效，未覆盖」，看起来一切正常，实际读的是错账号。

#### 已修（v3 提示，v4 补安全覆盖）

1. **副本新鲜度**：能 stat 源库时直接比较「副本 mtime vs 源库 mtime」；
   proot 看不到源库时按副本自身年龄判断（`COPY_STALE_MIN = 10` 分钟）。
```text
副本复制于 10-22 02:48（180 分钟前）
⚠️ 副本已 180 分钟未更新，里面可能是**上一个账号**的 cookie！
```
2. **账号变化提示**：读到的 `_uid` 与当前 `cookies.json` 不同时打印 `账号变化: A → B`。

3. **覆盖策略（v4 修正）**：

| 来源 | uid 相同 | uid 不同 |
|---|---|---|
| 新鲜（直接读源库 / 副本够新） | 旧 cookie 有效则不覆盖 | **自动覆盖 + 归档旧号** |
| **旧副本**（source_stale 或副本超过 10 分钟） | 同上，不覆盖 | **拒绝自动覆盖，要求 `--force`** |
| 读不到新 uid | 旧有效则不覆盖 | 旧有效则不覆盖 |
| 旧 cookies 无 `_uid` 但接口有效 | — | 不覆盖，要求 `--force` |

- v4 起**覆盖前一律备份** `cookies.json` → `cookies.json.bak.<时间戳>`，再按 uid 归档；
- 「旧副本 + uid 不同」不自动覆盖，专门防止「旧副本里的旧号反向覆盖当前有效新号」；
- `--force` 的语义仍是「即使同账号/来源旧也强制重写」。

```bash
# 正确流程：先复制、再 login via、最后核对 uid
cp /data/data/mark.via/app_webview/Default/Cookies \
   '/sdcard/网课工具/学习通/chaoxing/data/tmp/via_ck.db'
chmod 666 '/sdcard/网课工具/学习通/chaoxing/data/tmp/via_ck.db'
python3 cx.py login via
python3 cx.py login whoami     # 必须核对 puid
```

> **换账号时，「复制」和「login via」是两步，缺一不可。**
> 只跑 `login via` 读到的是旧副本里的旧账号。

### 坑：刚交完卷马上跑 `std`，会误报「我的=(空)」判错

**现象**：`apply --commit --yes` 刚返回「交卷成功」，立刻跑 `std`：

```text
题数: 25   对: 24   错: 1
 1 [错] 正确=D      我的=(空)      中国特色社会主义道路
```

看起来像「第 1 题没保存进去」。**其实保存是好的**，等几秒重跑就变 25/25 全对。

**原因**：批阅页的 `stuAnswerContent`（我的答案）字段在刚交卷时还没生成完整，
解析出来是空字符串 → `mine=[]` → 比对时判错。

**已修**：`cmd_std` 现在会检测「有 letters 但 mine 全空」这个特征，
自动等 3 秒重试最多 3 次，并打印 `⏳ 批阅数据还没生成完整` / `✅ 重试后已取到完整批阅数据`。
仍然全空才会按原样输出。

**给 agent 的教训**：看到「我的=(空)」**不要**立刻断定保存失败。
先用 `paper` 看选项后有没有 `*` 回显、或用批阅页的「得 X 分」字段交叉验证。
真实分数只能从批阅页的 `得<span> 4 </span>分` 里取，`work_detail()['score']` 常返回 None。

### 坑：已交卷时 `paper` 的 `selected` 不可信

**现象**：交卷后用 `paper` 看题，第 1 题显示 `A. 中国特色社会主义道路 *`，
但 `std` 说「我的答案=D」，平台也判 D 为对。

**原因**：`selected` 读的是页面隐藏 input 的 `value`（回显），
已交卷状态下它不代表本次提交的答案，可能读到别的记录。

**已修**：`cmd_paper` 检测到有题目带 `selected` 时，会先打印一行提示：

```text
（注：选项后的 * 是页面回显，已交卷时不一定等于本次提交的答案；查真实作答请用 std）
```

**判定真实作答和分数的唯一可信来源是 `std`**（批阅页）。

### 坑：题单解析不完整 = 有当前版本不支持的题型（v4 起直接拦截）

`parse_question` 目前只支持**选择题 / 判断题（按 A/B 选项渲染）**。
填空题、主观题没有 `choose/dxcheck` 选项结构，解析结果 `options=[]`，
旧版 `fetch_all` 会当空白页跳过；如果卷面混有这类题，就会出现：

```text
页面共 25 题，只解析出 22 题
```

**旧版会继续用 22 题生成计划、保存答案、甚至交卷 → 残缺卷。**
v4 起在 `load_paper` 做**题单覆盖校验**：进度条 `total` 与实际解析数不一致就中止：

```text
❌ 答题页解析不完整：页面共 25 题，只解析出 22 题。
   可能包含当前版本不支持的题型（填空题 / 主观题等），或页面结构已变化。
   已中止，避免生成残缺计划或交残缺卷。请先用 paper/prompt 核对题数。
```

处理原则：

- **不要试图绕过**这个校验（不要改 `total`、不要手工删题）；
- 先用 `paper` / `prompt` 确认卷面题型；纯选择题/判断题的作业不受影响；
- 含填空/主观题的作业：当前版本**不支持自动作答**，需要人工在 App/网页完成，
  或在工具里补做题型解析后再跑；
- `apply` 还会校验「计划的 qid 必须覆盖全部题目」，缺一题就拒绝写入。

### 坑：并发 / 快速连点会重复提交（v4 起有写锁）

`apply` / `redo` / `login via|browser|import|use` 这类会写 cookies 或提交答案的命令，
v4 起统一使用文件锁 `data/.cx.lock`（`O_EXCL` 原子创建）：

- 同一时间只允许一个写命令；第二个进程会输出
  `❌ 另一个 cx.py 正在执行写操作（N 秒前，pid=...）` 并**返回 exit code 9**；
- 正常结束后自动删锁；进程被强杀留下的锁，30 分钟后会自动清理；
- 确认没有进程在跑时，也可以手动删除 `data/.cx.lock`；
- 读命令（`list` / `inbox` / `std` / `paper` / `prompt` / `plan` / `solve`）不受锁影响。

> 目的：防止快速连点 `redo` 消耗多次重做机会，或两次 `apply --commit` 并发提交。
> 浏览器登录只在**保存阶段**加锁，不会在整个等待登录期间占用。

---

## 七、判定成功的标准

```bash
python3 cx.py list
```

看到：

```text
[已完成] 第一章选择题  workId=300000003
```

才算成功。**不要仅凭接口返回的 `status: true` 判断。**

---

## 八、典型参数（示例课程A · 第一章选择题）

```text
courseId       100000001
classId        200000002
workId         300000003
workAnswerId   <workAnswerId>
enc_task       abcdef0123456789abcdef0123456789
enc            74ec4a9722ec1ffbed40f2e9ba72d1de
userId         111111111
```

其它作业的 `workAnswerId` 和 `enc` 需要重新获取（`list` + 作业详情页）。

---

## 九、排查建议

| 现象 | 排查 |
|---|---|
| `std` 返回 None | 作业还没提交过，或还没批阅 |
| `std` 的「我的」列全空 | `times` 取错记录；现在会自动取 `activeIndex`，若仍空说明该作业只有一条记录 |
| `plan` 有未解决项 | 答案文本和选项文本对不上，检查 `prompt.json` |
| 提交成功但回读没变 | 作业已锁定，需要先 `redo` |
| `redo` 返回 `重做失败` | 检查 `cpi` 是否带上（现在会自动查） |
| 提交报「作业已完成」 | 可能已经交上了，去 `inbox` / `list` 确认 |
| `status` 报「无效的权限」 | 旧版本走 `mtaskmsgspecial` 的残留；现走 `stucoursemiddle`，不该再出现 |
| `paper` / `prompt` 报「已过时效，不能操作!」 | 作业已过截止时间/作答窗口关闭；`std` 仍可从批阅页读答案，或让老师重新开放 |
| `paper` / `prompt` 报「作业已完成，无法提交」 | 已交卷，要重答先 `redo` |
| `答题页解析不完整：页面共 N 题，只解析出 M 题` | 卷面含当前版本不支持的题型（填空/主观题）或页面改版；**不要绕过**，见「题单解析不完整」 |
| `❌ 另一个 cx.py 正在执行写操作` | 有另一个写命令在跑；等它结束，或确认无进程后删除 `data/.cx.lock`（返回码 9） |
| `交卷状态不一致：URL status=5 / stuStatus=4` | 用 `list` / `status` 人工确认，不要直接重试提交 |
| 登录提示「旧副本」「拒绝自动覆盖」 | 先重新复制 Via 数据库；确要覆盖旧副本内容时加 `--force` |
| 改完代码想快速自检 | `python3 cx.py list`（确认能连、能读课程） |

---

---

## 十、本地题库

`ans_bank.json` 会自动积累做过的题。
`prompt` 输出里的 `bank_hit` 字段是**按当前页面选项顺序映射后的字母**，
`bank_hit_texts` 是题库里的答案文本（最权威）；`bank_hit_risk=true` 时不要直接抄 `bank_hit`。

命中率高时可以跳过搜索，直接用 `bank_hit_texts` 核对后作答。

---

## 十一、v4 修复摘要（2026-10-22）

v4 在 v3 基础上集中修复了以下问题：

1. **题单覆盖校验（P0）**：`fetch_all` 返回解析数/总数/是否提前终止；
   `load_paper` 在「解析题数 < 页面总题数」时报错中止，杜绝含填空/主观题时
   静默丢题、生成残缺计划或交残缺卷。`apply` 额外校验计划 qid 覆盖全部题目。
2. **交卷状态判定（P1）**：`answer URL` 的 status 改用 `parse_qs` 解析，
   不再依赖参数顺序；URL status=5 但响应 `stuStatus=4` 时等 1 秒重查一次，
   仍不一致则明确报「状态不一致，请人工确认」。
3. **交卷表单 index（P1）**：改用页面进度条的真实页号，不再用 `len(qs)-1`，
   避免缺题时页号错位再次触发 stuStatus=5。
4. **login via 安全覆盖（P1）**：
   - 能读到源库时比较副本/源库 mtime；proot 下用副本年龄（10 分钟）判断；
   - **旧副本 + uid 不同 → 拒绝自动覆盖，要求 `--force`**，
     防止旧副本里的旧号反向覆盖当前有效新号；
   - 旧 cookies 有效但缺 `_uid` → 不覆盖（`--force` 才重写）；
   - 覆盖前一律备份 `cookies.json` 为 `.bak.<时间戳>`，再按 uid 归档。
5. **写操作互斥锁（P2）**：`apply` / `redo` / `login via|browser|import|use`
   使用 `data/.cx.lock` 文件锁，并发/快速连点返回 exit 9；
   浏览器登录只在保存阶段加锁；遗留锁 30 分钟自动清理。
6. **判断题/填空题/主观题现状**：判断题按 A/B 选项渲染时可用；
   填空题、主观题当前不支持自动作答，v4 起会明确报「解析不完整」并中止。

> v5 / v6 仅为文档修正；v7 新增 `select_pending_work()` 与 `paper-name`；v8 新增批阅页答案读取和 `apply --auto-fix`；v9 优化历史作业菜单选择；v10 新增历史详情只读；v11 新增选项乱序安全；v12（2026-11-03）新增题库按作业分组与 AI 题库优先。
---
## 2026-11-02 新增
- 新增 cx.select_pending_work(pending, course_name, work_title, name_of=None)：同名待办优先未完成，其次最新 workId。
- 仅新增函数；原有 CLI、提交、题库逻辑未改。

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
