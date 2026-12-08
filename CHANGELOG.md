# 更新日志

## v24 — 2026-12-08

- 主观题保存改为电脑版整卷表单（`/mooc-ans/work/addStudentWorkNewWeb` + `saveStatus=1`）
- 兼容两种录入字段：`answerEditor{qid}{空号}` 与 `answer{qid}`
- 保存后回读校验每题落库情况；`--commit` 走整卷表单提交
- 实测：20 题一次保存返回「保存成功」，回读 20/20 有答案

## v23 — 2026-12-08

- 主观题逐题保存后立即回读校验，未落库的题按失败处理
- 保存有失败时 `apply --commit` 一律不交卷，避免提交残缺/空白卷
- 保持 v22 的读题与交卷逻辑不变

## v22 — 2026-12-08

- 修复主观题交卷失败（“没有可用于交卷的题目”）：`commit_work` 现在接受只有空位的题目
- 主观题交卷表单用 `answer{qid}{空号}` 提交，答案表支持文本列表
- 保持 v21 的读题 / 逐题保存逻辑不变

## v21 — 2026-12-08

- 适配主观题（简答题 / 论述题 / 材料分析）：`paper`、`prompt`、`apply` 均可读可写
- 新增 `parse_desktop_questions()`：从电脑版答题页解析全部题目与空位
- 主观题作答按 `answer{qid}{空号}` 逐题保存（先只保存、确认后再交卷）
- 保持 v20 的选择题（单选/多选/判断/填空）逻辑不变

## v20 — 2026-12-06

- 修复讨论模块教师提问型话题题干为空：`<p class="stuFont topicContent">` 为空时改用 `<h3 class="bt">` 标题作为题干
- 修复讨论详情正文正则：`topicContent` 是 `<p>` 不是 `<div>`，不再误抓后续页面内容
- 讨论列表项在正文为空时自动用标题兜底

## v19 — 2026-12-05

- 修复 `work_detail` 把题目哈希中的 `3004` 误判成 `无效的权限 / 页面已失效（3004）`，导致已完成作业的只读回退失效、读不到题目
- 错误页判断改为只在「没有 `questionLi` 且确有 errCode=3004」时生效
- 已完成作业现在会正常走详情页只读取题（题干 / 选项 / 正确答案可读，不可交卷）

## v18 — 2026-11-29

- 修复新版作业详情页 `resultNum` 成绩节点无法读取最新章节分数
- 清理脚本中的示例课程名等隐私信息，移除缓存文件
- 保持 v17 的提交参数与功能逻辑不变

## v17 — 2026-11-27

- 修复 `load_paper` 丢失 `checkIntegrity` / `cpi` / `msgId`，导致「无效的作答记录」

## v16 — 2026-11-11

- 新增 `read_paper_for_app(s, course_id, class_id, work_id, enc_task)`
- 刷新待办并取最新 `enc_task`
- `work_detail.url` 为 `/mooc2/work/view` 时直接读批阅页
- 为 `/mooc2/work/dowork` 时按可作答读取，旧上下文失败自动重试
- 4 页并行读活动页，返回 `reviewOnly` / `activeHint`

## v13 — 2026-11

- 新增学习通讨论命令与防重复回复
- 查询页待办 / 讨论查询

更早版本（v4 ~ v6 修复摘要）见 [docs/PITFALLS.md](docs/PITFALLS.md)，完整历史见 [git 提交历史](https://github.com/NOUOYZ/chaoxing_tools/commits/main)。
