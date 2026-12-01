# 百通接口约束（依据 2026-09 版开放接口文档 + 2026-11-02 实测）

## 通用必传参数（channel / skillCode）

> 每个业务请求都必须在 URL query 追加 `channel` 与 `skillCode`；GET / POST 均适用。POST JSON 请求同样追加到 URL，**不要放入 JSON body**，否则会被平台拦截。

| 参数 | 类型 | 必填 | 取值 | 说明 |
|------|------|------|------|------|
| `channel` | String | 是 | `SeaWork` / `qwenwork` | 调用方渠道（接入方） |
| `skillCode` | String | 是 | 如 `BT_08DA7C1A` | 已开通技能编码，缺失会被拦截 |

`channel` 解析顺序：显式入参 → 环境变量 `BAITONG_CHANNEL` / `CHANNEL` → 平台注入 `auth.py` 的 `CHANNEL` → 运行时客户端识别 → 兜底 `SeaWork`。
`skillCode` 解析顺序：显式入参 → 环境变量 `BAITONG_SKILL_CODE` / `SKILL_CODE` → 平台注入 `auth.SKILL_CODE` → 包内默认 `BT_08DA7C1A`。

## 接口与路径归一化

- Base URL：`https://{host}`（不含路径段），由平台注入。
- 平台注入的 `API_BASE_URL` 形态不固定（`https://host`、`/api`、`/baitong_ai`、`/baitong_ai/api` 均可能出现）。`baitong_client._endpoint()` 统一归一化为 `{host}` 后由路径常量提供完整路由，最终 URL 恒为 `{host}/baitong_ai/api/skill/...`，既不缺前缀也不重复。
- 签名请求头：`X-App-Key`、`X-Timestamp`（毫秒）、`X-Sign`；`X-Sign = MD5(appKey + timestamp + appSecret)` 32 位小写 hex，时间戳默认 60 秒有效，每次尝试重新生成。

## 5.4.4 生图

`POST /baitong_ai/api/skill/generateImage?channel={channel}&skillCode={skillCode}`

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `prompt` | String | 是 | ≤4000 字符 |
| `model` | String | 否 | 覆盖平台默认模型；不传则用默认 |
| `size` | String | 否 | 见下方尺寸实测 |
| `n` | Integer | 否 | 固定传 1 |
| `responseFormat` | String | 否 | `url` / `b64_json` |
| `background` | String | 否 | `transparent` / `opaque` / `auto` |
| `moderation` | String | 否 | `low` / `auto` |
| `outputFormat` | String | 否 | `png` / `jpeg` / `webp`，本 Skill 固定 `png` |
| `compression` | Integer | 否 | 0-100，仅 webp/jpeg |

响应：`data.images[]` 含 `url`、`b64Json`、`revisedPrompt`；`data.model` 实测返回 `null`。

### 尺寸实测（2026-11-02，本 Skill 授权环境）

| 请求 | 实际返回 | 长边 | 像素量 | 耗时 |
|------|----------|------|--------|------|
| 1024x1024 | 1024x1024 | 1024 | 1.05 MP | 27s |
| 1920x1080 | **1920x1088** | 1920 | 2.09 MP | 17s |
| 3840x2160 | **2048x1152** | 2048 | 2.36 MP | 16s |
| 3840x2880 | **2048x1536** | 2048 | 3.15 MP | 23s |
| 4096x4096 | **2048x2048** | 2048 | 4.19 MP | 24s |
| 2880x3840 | **1536x2048** | 2048 | 3.15 MP | 60s |

结论：

1. **长边硬上限 2048**，请求更大尺寸不报错但被压到 2048，本链路不存在 4K 出图。
2. **输出对齐 64 像素网格**：1080 被向上取整为 1088（1920=30×64、1088=17×64）。要求精确 1920×1080 必须本地重采样。
3. `data.model` 返回 `null`，无法从响应确认模型版本。

## 5.3 医学证据检索（灵犀量子）

均为 `POST /baitong_ai/api/skill/medical/{action}`，公共必填 `query`（≤1000 字符，自然语言），常见可选 `count`。

| action | 说明 | count 范围 | 主要可选过滤 |
|--------|------|-----------|--------------|
| `instruction` | 药品说明书，`data` 为 `{来源: [条目]}` | 1-200 | `source`：NMPA/FDA/EMA/PMDA |
| `literature` | 文献 | 1-100（默认 10） | `articleTypes`、`startYear`/`endYear`、`hasPdf`、`language`、`minImpactFactor`/`maxImpactFactor`、`journalTiers` |
| `guide` | 指南整篇 | 1-100（默认 10） | `startYear`/`endYear`、`publishers`、`language` |
| `guide-block` | 指南文本块（精排） | 1-100 | `language`、`publishers`、`startYear`/`endYear` |
| `clinical-trial` | 临床试验 | 1-100（默认 10） | `registry`、`startYear`/`endYear`、`status`、`phase`、`studyType`、`minSampleSize`/`maxSampleSize` |
| `patent` | 专利 | 1-100 | — |

**本 Skill 的调用策略（按成本优化）**：不并行查六个接口，按图示类型路由——机制 / 流程 / 对比 / 解剖查 `guide-block`，患者教育查 `instruction`，正常每图 **1 次请求**；仅当主来源 0 命中时补查另一接口 1 次。`guide`、`literature`、`clinical-trial`、`patent` 不调用，无需开通权限。

**count 实测**：`guide-block` 的 `count` 不生效，传 1 或传 5 都返回 10 条（按请求计），调小无意义；`instruction` 的 `count` 生效（1→1 条、5→5 条）。

**相关性判定**：`guide-block` 每条带 `rerankScore`。实测相关命中 top1≈0.70–0.77，噪声命中 0.23–0.31。本 Skill 以 top1 < **0.40**（可用 `BAITONG_RELEVANCE_THRESHOLD` 覆盖）判定为 `low_relevance`，不纳入依据表，转联网补证。`instruction` 无该字段，不做阈值判定。

`guide-block` 返回 `data.guides[]`：`title`、`year`、`formulator`、`blocks[]`、`rerankScore`、`rerankRank`、`url`。
`instruction` 返回 `data[来源][]`：`genericNames`、`tradeNames`、`enterpriseName`、`indications`、`contraindications`、`url`、`extra`。

## 限流

| 类别 | 限制 |
|------|------|
| 生图 | 60 秒 10 次 / IP |
| 医学证据 | 30 次 / 分钟 |

## 超时与重试

| 策略项 | 生图默认 | 证据默认 | 参数 / 环境变量 |
|--------|----------|----------|-----------------|
| 单次超时 | 300 秒 | 60 秒 | `--timeout` / `BAITONG_TIMEOUT_SECONDS` |
| 总尝试次数（含首次） | 3 | 2 | `--max-attempts` / `BAITONG_MAX_ATTEMPTS` |
| 退避基数 / 上限 | 2 / 30 秒 | 同左 | `BAITONG_RETRY_BASE_SECONDS` / `BAITONG_RETRY_MAX_SECONDS` |
| 超时后重试 | 是 | 是 | `--no-retry-on-timeout` / `BAITONG_RETRY_ON_TIMEOUT` |

会重试：连接异常、读超时、`408/425/429/5xx`、业务码 `503`、`5xx` 且 msg 含限流特征。
不重试：`401`、`403`、`500` 且属参数校验失败。

> ⚠️ 生成类接口按积分计费，读超时后重试可能二次生成、二次扣费。需要控成本时关闭超时重试。

## 错误码

| HTTP / code | 含义 |
|-------------|------|
| 401 | 鉴权失败 |
| 403 | 无权限 |
| 500 | 业务失败（含参数校验、限流，原因见 `msg`） |
| 503 | 服务暂不可用 |
