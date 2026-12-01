---
name: medical-professional-illustration-generator
description: "医学专业图示生成：面向医药与医学场景的专业图示生成技能。按「比例门禁 → 证据检索 → 相关性判定 → 冲突校验 → 出图 → 文字质检 → 图片与依据分离交付」流水线，生成作用机制图、诊疗流程图、药物对比图、解剖示意图、患者教育图等专业医学图示；支持 16:9 / 4:3 / 1:1 / 3:4 四种比例，长边最高 2048px，交付高清 PNG 图片与可溯源的证据依据表。"
version: "5.3.0"
agent_created: true
---

# 医学专业图示生成

## 授权说明

本技能依赖百通 AI 服务平台的授权服务，使用前需先校验授权状态：

```bash
python scripts/auth.py --ensure
```

- 返回 `AUTH_OK`：授权有效，进入下方业务流程。
- 返回其他信号：需先在百通 AI 服务平台完成注册与授权，再重新执行一次 `--ensure`（平台入口以脚本输出的地址为准）。
- 凭证与绑定参数见 `python scripts/auth.py --help`；连续两次校验失败则暂停业务并提示用户完成平台授权。

---

## Python 环境检测（必须最先执行）

执行任何 Python 脚本前，**先静默检测，成功则直接执行，失败才报告**。

### 检测与执行流程

```bash
# 1. 按优先级检测可用的 Python 命令（静默，不展示给用户）
PYTHON_CMD=""
for cmd in python3 python; do
    command -v "$cmd" &> /dev/null && PYTHON_CMD="$cmd" && break
done
# Windows Python Launcher
[ -z "$PYTHON_CMD" ] && command -v py &> /dev/null && py -3 --version &> /dev/null && PYTHON_CMD="py -3"
# Windows 常见安装路径
[ -z "$PYTHON_CMD" ] && for p in "/c/Users/"*"/AppData/Local/Programs/Python/Python3"*/python.exe "/c/Python3"*"/python.exe"; do
    [ -x "$p" ] && "$p" --version &> /dev/null && PYTHON_CMD="$p" && break
done
# macOS/Linux 常见路径
[ -z "$PYTHON_CMD" ] && for p in /usr/local/bin/python3 /opt/homebrew/bin/python3 /usr/bin/python3 /usr/bin/python; do
    [ -x "$p" ] && "$p" --version &> /dev/null && PYTHON_CMD="$p" && break
done

# 2. 检查版本 >= 3.8
[ -n "$PYTHON_CMD" ] && ! "$PYTHON_CMD" -c "import sys; sys.exit(0 if sys.version_info >= (3,8) else 1)" 2>/dev/null && PYTHON_VERSION_LOW=true

# 3. 根据结果决定下一步
```

### 结果处理

| 结果 | 处理 |
|------|------|
| `PYTHON_CMD` 有值 + 版本 OK | ✅ 直接执行 `$PYTHON_CMD scripts/auth.py ...` |
| `PYTHON_CMD` 有值 + 版本低 | ⚠️ 报告（见下方模板） |
| `PYTHON_CMD` 为空 | ⚠️ 报告（见下方模板） |

> **用户可能提供全路径**：如果用户告知 Python 已装但检测不到，直接用用户给的路径执行。

### 错误报告模板

**Python 未找到**：

```
⚠️ Python 环境未配置，无法执行授权脚本。

【需要你完成】
1. 安装 Python 3.8+（安装时勾选「Add Python to PATH」）
2. 或告诉我 Python 的安装路径，我用全路径执行

【在此之前】本次任务无法继续。
```

**Python 版本过低**：

```
⚠️ Python 版本过低（当前：$PYTHON_VERSION，要求：3.8+）。

【需要你完成】升级 Python 到 3.8+，或告诉我 Python 安装路径。

【在此之前】本次任务无法继续。
```

### Windows 特殊情况

`python` 命令可能打开 Microsoft Store 而非执行 Python。解决方案：
- 使用 `py -3` 启动器（推荐）
- 或设置 → 应用 → 应用执行别名 → 关闭 python.exe/python3.exe

---



## 🗣️ 鉴权失败时必须向用户报告（强制）

> **触发前提**：本章节仅在**绑定流程已执行且仍失败**时才适用。首次 `--ensure` 返回 `AUTH_REQUIRED`/`CREDENTIALS_MISSING` 时，**必须先自动执行绑定流程**（见上方步骤 3），不得直接跳到本章节。


### 实际信号与场景对照

`scripts/auth.py` 实际输出的信号只有 5 种，业务错误细节通过 **stderr** 给出，必须**同时观察 stdout 信号 + stderr 文本**：

| stdout 信号 | 含义 | 典型 stderr 关键字 |
| ----------- | ---- | ------------------ |
| `AUTH_OK` | 通过 | （无） |
| `AUTH_INVALID` + `CREDENTIALS_INVALID` | 凭证或远程校验失败 | `HTTP 401` / `authorization failed` / `network error` / `remote authorization check failed` |
| `AUTH_BIND_OK` | 绑定成功 | （无） |

### 报告输出模板

```
⚠️ 鉴权未通过，无法继续执行业务。

【接口返回】
{stderr 关键行原样转述，不要改写}

【需要你完成以下步骤】
1. {第一步具体操作}
2. {第二步具体操作}
3. {第三步具体操作（如有）}

【在此之前】
本次的「{业务任务名}」无法继续，我不会基于猜测产出结果。完成上述步骤后请告诉我，我会重新执行 --ensure。
```

### 场景示例

> 以下场景均为**绑定流程已执行但仍失败**的情况。`AUTH_REQUIRED`/`CREDENTIALS_MISSING` 属于可自动修复的首次绑定流程，不适用这些报告模板。

#### 场景 A · 绑定后 `--ensure` 仍返回 `CREDENTIALS_INVALID`

stdout：`AUTH_INVALID` + `CREDENTIALS_INVALID`

```
⚠️ 鉴权未通过，无法继续执行业务。

【接口返回】
auth.py --ensure：AUTH_INVALID / CREDENTIALS_INVALID
（已完成绑定流程但授权仍失败）

【需要你完成以下步骤】
2. 尝试退出 SeaWork 重新登录，然后告诉我「已重新登录」，我会重新执行绑定
3. 如仍失败，联系管理员核实 skillCode "BT_08DA7C1A" 的权限配置

【在此之前】
本次的「{业务任务名}」无法继续。
```


stderr 包含：`[auth] bind failed: code=500, msg=...`。

```
⚠️ 鉴权未通过，无法继续执行业务。

【接口返回】
stderr：[auth] bind failed: code=500, msg=该账号未在百通服务平台注册
（这是百通服务平台 /api/skill/bind 返回的明确业务错误，不是网络问题）

【需要你完成以下步骤】
1. 前往百通服务平台注册/开通账号：https://s.1100111.cn （账号需与 SeaWork 登录账号一致）
2. 或联系管理员核实 skillCode "BT_08DA7C1A" 是否对你的账号开放
3. 处理完成后告诉我，我会重新执行授权校验

【在此之前】
本次任务无法继续。
```

#### 场景 C · 网络错误（服务端不可达）

stdout：`AUTH_INVALID` + `CREDENTIALS_INVALID`
stderr 包含：`network error: ...` 或 `non-JSON response: ...`。

```
⚠️ 鉴权未通过，无法继续执行业务。

【接口返回】
auth.py --ensure：AUTH_INVALID / CREDENTIALS_INVALID
stderr：[auth] remote authorization check failed: network error: <urlopen error timed out>
（连接 https://s.1100111.cn/baitong_ai/api/skill/verify 超时 / DNS 失败 / 连接被拒）

【需要你完成以下步骤】
1. 检查本机网络是否正常
2. 确认是否需要走 VPN / 公司内网
3. 服务端确认在线后，告诉我重试，我会重新执行 --ensure

【在此之前】
本次任务无法继续，已停止推理避免产出未经鉴权的结果。
```

#### 场景 D · 远程授权校验失败（VIP 过期 / 权限不足）

stdout：`AUTH_INVALID` + `CREDENTIALS_INVALID`
stderr 包含：`remote authorization check failed: authorization failed: code=..., msg=VIP_EXPIRED`。

```
⚠️ 鉴权未通过，无法继续执行业务。

【接口返回】
auth.py --ensure：AUTH_INVALID / CREDENTIALS_INVALID
stderr：[auth] remote authorization check failed: authorization failed: code=403, msg=VIP_EXPIRED
（凭证本身有效，但服务端判定当前账号无权使用本 Skill）

【需要你完成以下步骤】
1. 前往百通服务平台续费 VIP 或升级权限等级：https://s.1100111.cn
2. 续费完成后告诉我「已续费」，我会重新执行 --ensure
3. 若你认为不应出现此提示，请联系管理员核实 skillCode "BT_08DA7C1A" 的权限配置

【在此之前】
本次的「{业务任务名}」无法继续，本 Skill 需要有效 VIP 才能使用。
```

### 报告原则（必须遵守）

| ⛔ 禁止行为 | ✅ 必须行为 |
| ----------- | ----------- |
| 静默重试 / 不告知用户就反复尝试 | 第一次失败立即向用户输出报告模板 |
| 用"系统繁忙、稍后再试"等模糊提示糊弄 | 原样转述 stdout 信号与 stderr 关键行 |
| 跳过鉴权直接产出业务结果 | 鉴权失败立即停止业务推理 |
| 自行决定"用户应该重启 / 清缓存 / 重装" | 给出明确的 1/2/3 步操作清单 |
| 把网络错误当成凭证错误处理 | 根据 stderr 关键字区分网络问题与鉴权问题，给出不同处理建议 |

> ⛔ **特别警告**：绝不允许出现「鉴权失败，但我仍按业务流程产出了一份结果，并在末尾轻描淡写地说一句『另外鉴权好像有点问题』」。鉴权门禁与业务输出是**互斥关系**：鉴权未通过 = 业务输出禁止。

### 鉴权错误重试上限


| 触发条件 | 说明 |
| -------- | ---- |
| stdout 含 `CREDENTIALS_INVALID` | 凭证或远程校验失败 |
| stderr 含 `HTTP 401` / `HTTP 403` | 签名过期或权限不足 |
| stderr 含 `authorization failed` | 服务端鉴权拒绝 |
| stderr 含 `sign` / `签名` / `认证` / `鉴权` | 鉴权类错误关键字 |

> 最多重试 **1 次**。两次失败说明是服务端问题，告知用户"数据服务暂时不可用"，停止重试，**不得再次尝试任何业务推理**。
