# 更新日志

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

更早版本（v4 ~ v6 修复摘要）见 [docs/PITFALLS.md](docs/PITFALLS.md)，完整历史见 [git 提交历史](https://github.com/NYZ1108/chaoxing_tools/commits/main)。
