# 已知问题与踩坑

> chaoxing_tools · 限制、差异与常见坑

[← 返回 README](../README.md) · [命令](COMMANDS.md) · [接口](API.md) · [踩坑](PITFALLS.md)

## 目录

- [关键坑（血泪教训）](#关键坑血泪教训)
- [v4 修复摘要（2026-10-22）](#v4-修复摘要2026-10-22)
- [题库与缓存](#题库与缓存)

## 关键坑（血泪教训）


<details>
<summary>① 交卷返回 `stuStatus=5` 是假成功（最严重）</summary>


`apply --commit` 可能报告：

```text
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

</details>

<details>
<summary>② 换账号时 `login via` 可能读到旧账号</summary>


Ubuntu 终端是 proot 环境，**看不到 `/data/data`**，所以每次都是读副本
`data/tmp/via_ck.db`。**这个副本只有重新复制才会更新。**

如果刚在 Via 登录了新号，却只跑 `login via`，读到的是**上一个账号**。

现在会提示：

```text
副本复制于 10-22 02:48（180 分钟前）
⚠️ 副本已 180 分钟未更新，里面可能是**上一个账号**的 cookie！
```

**正确做法**（复制 + 登录是两步）：

```bash

</details>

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

<details>
<summary>③ 刚交完卷马上查分会误报「我的=(空)」</summary>


`apply --commit --yes` 刚返回「交卷成功」，立刻跑 `std` 可能看到：

```text
题数: 25   对: 24   错: 1
 1 [错] 正确=D      我的=(空)      中国特色社会主义道路
```

**这不代表没保存成功。** 批阅页的「我的答案」字段刚交卷时还没生成，
等几秒重跑就是 25/25 全对。

`std` 现在会自动检测这种情况，等 3 秒重试最多 3 次，看到
`⏳ 批阅数据还没生成完整` 属正常，不是报错。

**真实分数**只认批阅页里每题的 `得 X 分`，`status` 和 `work_detail()['score']` 都拿不到分。

</details>

<details>
<summary>④ 已交卷时 `paper` 选项后的 `*` 不可信</summary>


`*` 是页面回显，可能不是本次提交的答案。**查真实作答请用 `std`。**

</details>

<details>
<summary>⑤ 选项是乱序的（randomOptions=true）</summary>


同一道题每次打开，A/B/C/D 对应的选项文本都不一样。

**绝对不能直接用字母作答**，必须用**答案文本**反查当前页面的选项。

```python

</details>

# ❌ 错：批阅页说 A，我就填 A
# ✅ 对：批阅页说"共产主义"，我在当前页面找"共产主义" → 是 B → 填 B
```

`plan` 命令已经处理了这一点（用文本匹配）。

<details>
<summary>⑥ 多选题不能带逗号</summary>


```python

</details>

# ❌ 错：  "B,C,D"
# ✅ 对：  "BCD"
```

单选题单字母 `A` 无影响，所以**只测单选题看不出这个 bug**。

<details>
<summary>⑦ 批阅页的 times 要取最新</summary>


`std` 默认自动读 `activeIndex`（最新记录索引）。
如果手动指定 `--times`，要注意那是**第几次作答记录**，不是题号。

</details>

<details>
<summary>⑧ 重做接口必须带 `cpi`（这个坑踩了很久）</summary>


```http
GET /work/phone/redo
  courseId + classId + cpi + workId + workAnswerId   →  {"msg":"success!","status":1}
  （少 cpi，其它随便怎么组）                          →  {"msg":"重做失败","status":0}
```

之前漏了 `cpi`，试了 6 种组合全失败，误以为「纯 cookie 调不通、只能去 App 点」。
**加上 `cpi=<cpi>` 立刻就成功了**，并且立刻生效（作业变「未提交」，重做次数 -1）。

`cx.py redo` 会自动查 `cpi`，一般不用手动传。

</details>

<details>
<summary>⑨ 重做不会清零成绩</summary>


重做只是把作业重新打开，**最终成绩仍保留上一次的分数**。
实测重做后 `status` 显示「未提交」，但详情页「最终成绩」还是 100。

</details>

<details>
<summary>⑩ 「社会主义」和「中国特色社会主义」会撞车</summary>


同一题里这两个选项互为子串，如果答案文本是「社会主义」，
早期的「取第一个子串命中」逻辑会匹配错。

现在 `match_option()` 改为**取长度最接近的候选**，且出现并列歧义时直接放弃
（标记未解出），不会瞎猜。

</details>

<details>
<summary>⑪ 题库必须存「选项文本」，不能只存字母</summary>


`randomOptions=true` 下选项顺序每轮都变，只存字母等于赌运气。
`remember(..., texts=[...])` 会同时存文本，`plan` / `solve` 优先用文本重建。

</details>

<details>
<summary>⑫ 选项解析：空页面会产出「幽灵题」</summary>


`fetch_all` 早期无条件 `out.append(q)`。作业已交或参数不对时，
`doHomeWork` 返回的是空页（实测「导论」返回过 301 个空题），
于是解析出一堆 qid 为空、无选项的假题，一路带到 plan 里。

现在 `fetch_all` 会校验 `qid` 和 `options` 都存在才收，
连续 3 次解析失败就停，不再空转 300 次。

</details>

<details>
<summary>⑬ `logged_in()` 也踩过 `i.chaoxing.com/base` 的坑</summary>


`cx.py login` 修好之后，`cx.py` 里还留着一份旧实现：

```python
r = robust(s, "get", "https://i.chaoxing.com/base")
return "passport2.chaoxing.com" not in str(r.url)   # 永远 False
```

后果：`ensure_session()` 会误判未登录 → 去走账号密码登录 →
而你是 cookie 登录、没存密码 → 直接抛异常。

**同一段逻辑在两个文件里各写一遍，改一处漏一处。**
现在 `logged_in()` 也改成打 `backclazzdata` 业务接口。

</details>

<details>
<summary>⑭ `apply` 的「回写题库 N 条」会虚报</summary>


控分时故意答错的题**不入库**，但提示语直接用了「保存成功数」当回写数。
现在分成两行报：实际回写几条、几条故意错的未入库。

</details>

<details>
<summary>⑮ 选项文本是脏的：「A.社会主义已选择」</summary>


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

</details>

<details>
<summary>⑯ `paper` 里 `text[2:]` 的兼容切片已删</summary>


清洗前那段 `o["text"][2:] if o["text"][:1] == o["choice"]` 是必要的，
清洗后就变成冗余且危险（正文以字母开头会被误切）。已删除。

</details>

<details>
<summary>⑰ 题单解析不完整会被拦截（v4）</summary>


当前只支持**选择题 / 判断题（按 A/B 选项渲染）**。填空、主观题没有选项结构，
旧版会静默跳过；混有这类题的卷面就会出现「页面共 25 题，只解析出 22 题」，
继续跑会生成残缺计划、保存残缺答案、甚至交残缺卷。

v4 起 `paper` / `prompt` / `apply` 都直接报错并中止：

```text
❌ 答题页解析不完整：页面共 25 题，只解析出 22 题。
   可能包含当前版本不支持的题型（填空题 / 主观题等），或页面结构已变化。
   已中止，避免生成残缺计划或交残缺卷。请先用 paper/prompt 核对题数。
```

含填空/主观题的作业当前版本**不支持自动作答**，需要人工处理；
纯选择/判断题作业不受影响。`apply` 还会校验「计划 qid 必须覆盖全部题目」。

</details>

<details>
<summary>⑱ 并发 / 快速连点会重复提交（v4 起加写锁）</summary>


`apply` / `redo` / `login via|browser|import|use` 使用 `data/.cx.lock` 文件锁：

- 同一时间只允许一个写命令；第二个进程输出「另一个 cx.py 正在执行写操作」并返回 **exit 9**；
- 正常结束自动删锁；进程被强杀留下的锁 30 分钟后自动清理；
- 读命令（`list` / `std` / `paper` / `prompt` / `plan` / `solve` 等）不受影响。

目的：防止快速连点 `redo` 消耗多次重做机会、或两个 `apply --commit` 并发提交。
浏览器登录只在保存阶段加锁，不会占着锁等用户登录。

</details>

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
