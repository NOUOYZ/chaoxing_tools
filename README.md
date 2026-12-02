# 学习通（超星）作业工具

![License](https://img.shields.io/badge/license-MIT-blue)
![Python](https://img.shields.io/badge/python-3.8%2B-3776AB)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-4B5563)
![Stars](https://img.shields.io/github/stars/NOUOYZ/chaoxing_tools?style=flat)
![Last commit](https://img.shields.io/github/last-commit/NOUOYZ/chaoxing_tools)

纯 cookie 驱动的学习通作业工具：读题、作答、交卷、读标准答案、申请重做。不需要抓 App 包。

> [!WARNING]
> **免责声明**：本项目仅供学习与技术研究使用。使用本工具可能违反平台用户协议，账号风险与使用后果由使用者自行承担。请勿用于商业售卖或代刷牟利。

## 特性

- **读题**：拉取作业全部题目，含选择、判断、填空、多选
- **作答**：按答案文件保存，支持控分（目标分数 / 错题比例）
- **交卷**：交卷前重新取隐藏字段，避免 `stuStatus=5` 假成功
- **读答案**：从批阅页读取标准答案
- **重做**：申请重做并再次提交
- **多账号**：自动归档，不覆盖旧号

## 快速开始

```bash
# 1. 安装依赖（注意是 pycryptodome，不是 pycrypto）
pip install requests pycryptodome

# 2. 登录：电脑弹浏览器，安卓走 Via
python3 cx.py login browser
# 或
python3 cx.py login via

# 3. 查看待办作业
python3 cx.py list
```

## 常用命令

| 命令 | 作用 |
|---|---|
| `list` | 列出待办作业 |
| `paper` | 读取指定作业题目 |
| `status` | 查看作业状态与分数 |
| `submit` | 保存并交卷 |
| `answers` | 读取批阅页标准答案 |
| `redo` | 申请重做 |
| `login browser` | 电脑弹浏览器登录 |
| `login via` | 安卓从 Via 读取 cookie |
| `login import` | 手动导入 cookie |

完整命令与参数见 [docs/COMMANDS.md](docs/COMMANDS.md)。

## 文档

| 文件 | 内容 |
|---|---|
| [docs/COMMANDS.md](docs/COMMANDS.md) | 全部命令、登录方式、交卷流程、控分 |
| [docs/API.md](docs/API.md) | 核心接口与作业状态判定 |
| [docs/PITFALLS.md](docs/PITFALLS.md) | 18 条踩坑记录、题库与缓存 |
| [AGENTS.md](AGENTS.md) | 给 AI Agent 的调用手册 |
| [CHANGELOG.md](CHANGELOG.md) | 版本更新记录 |

## 目录结构

```text
chaoxing_tools/
├── cx.py
├── README.md
├── AGENTS.md
├── CHANGELOG.md
├── VERSION.txt
└── docs/
    ├── COMMANDS.md
    ├── API.md
    └── PITFALLS.md
```

发布包只包含代码和文档，不含 `cookies.json`、题库缓存或任何账号数据。

## 安全提醒

- `cookies.json` 等同账号登录态，不要提交到仓库或发给他人
- 仓库 `.gitignore` 已忽略 `cookies/`、`data/`、`*.log`
- 建议先用测试账号验证

## License

[MIT](LICENSE)
