# 接口参考

> chaoxing_tools · 逆向接口与流程

[← 返回 README](../README.md) · [命令](COMMANDS.md) · [接口](API.md) · [踩坑](PITFALLS.md)

## 核心接口参考


### 读题

```http
GET /mooc-ans/work/phone/doHomeWork
  courseId, classId, workId, workAnswerId, knowledgeid=0
  enc, mooc=1, source=0, index=N, checkIntegrity=true
```

`index` 是题号（从 0 开始），可以直接翻页读题，不需要提交。

### 保存 / 交卷

```http
POST /mooc-ans/work/phone/doNormalHomeWorkSubmit?tempSave=true|false
```

表单字段（从页面 `#submitTest` 动态提取）：
`workRelationAnswerId` `knowledgeid` `enc` `encWork` `courseId`
`workRelationId`(=workId) `classId` `workTimesEnc`
`answer{qid}` / `answers{qid}`（多选带 s）`type{qid}` `score{qid}`
`questionId` `index` `tempSave`

### 读标准答案

```http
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

```http
GET /mooc-ans/work/phone/redo
  workId, classId, courseId, workAnswerId
```

`status == 1` 表示成功。纯 cookie 下会失败。

## 作业状态判定

看作业列表 `/mooc-ans/work/stu-work` 里的文本：

| 文本 | 含义 |
|---|---|
| 已完成 | 交卷成功 |
| 待重做 | 已提交但未达满分（某些课要求全对） |
| 未交 | 还没提交 |

**注意**：`stuStatus=5` 不代表交卷成功，它对应 `backdohereV2`（允许重做）。
