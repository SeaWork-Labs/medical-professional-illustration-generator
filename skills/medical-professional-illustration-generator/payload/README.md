# 医学专业图示生成 v5.3.0

比例门禁 → 灵犀量子证据检索 → 相关性判定 → 冲突校验 → 出图 → 文字质检 → 图片与依据分离交付。

## 安装与预检

```bash
python -m pip install -r requirements.txt
python -c "import httpx, PIL; print('deps ok')"
```

依赖缺失时脚本返回 `missing_dependency`，**不会**在出图之后再报错。

## 标准用法

```bash
# 0. 权限自检（不消耗出图积分）
python scripts/diagram.py doctor

# 1. 比例不确定时先问用户；列出四个选项及交付像素
python scripts/diagram.py ratios

# 2. 检索证据（按类型路由，正常 1 次请求）
python scripts/diagram.py evidence --request "司美格鲁肽降糖机制图" --ratio 16:9 \
  --query "司美格鲁肽 降糖 机制"

# 3. 出图 + 依据表（--selected 必填，全部无支撑力时写 none）
python scripts/diagram.py generate --request "司美格鲁肽降糖机制图" --ratio 16:9 \
  --evidence output/evidence.json --selected 6,11 \
  --elements "GLP-1受体激动剂;胰岛β细胞;促进胰岛素分泌;抑制胰高血糖素分泌" \
  --layout "三段式：左血循环、中胰岛、右肝脏" \
  --title "司美格鲁肽·降糖机制" --out-dir output

# 4. 文字质检：必须看 5 张 2 倍裁切图，不要看缩略图
python scripts/diagram.py inspect --image output/司美格鲁肽·降糖机制_16x9_1920x1080.png
```

产物：`output/<标题>_16x9_1920x1080.png` 与 `output/<标题>_16x9_依据.md`。

## 比例与交付尺寸（实测固化）

| 比例 | 请求尺寸 | 交付尺寸 | 处理 |
| --- | --- | --- | --- |
| 16:9 | 2048x1152 | 1920x1080 | LANCZOS 重采样 |
| 4:3 | 2048x1536 | 2048x1536 | 原样 |
| 1:1 | 2048x2048 | 2048x2048 | 原样 |
| 3:4 | 1536x2048 | 1536x2048 | 原样 |

2026-11-02 实测边界：

- 长边硬上限 **2048**，请求 4K 不报错但会被压到 2048（最高约 4.19 MP）。
- 输出对齐 **64 像素网格**，请求 1920x1080 实得 1920x1088，故 16:9 走"原生 2048x1152 → 重采样"。
- 响应 `data.model` 为 `null`，无法确认模型名；不传 `model` 时沿用平台默认。

## 检索成本与相关性

- 按类型路由，**每图正常 1 次请求**：机制 / 流程 / 对比 / 解剖 → `guide-block`；患者教育 → `instruction`。
- 主来源 0 命中才补查另一接口 1 次；`guide`、`literature`、`clinical-trial`、`patent` 不调用。
- `guide-block` 的 `count` 不生效（传 1 与传 5 均返回 10 条）；`instruction` 的 `count` 生效。
- 指南条目带 `rerankScore`：top1 低于阈值（默认 **0.40**，可用 `BAITONG_RELEVANCE_THRESHOLD` 调整）判为 `low_relevance`，不再当依据使用。

## 退出码

| 码 | 含义 |
| --- | --- |
| 0 | 成功 |
| 1 | 参数、依赖或接口错误 |
| 2 | 未确定比例（需先询问用户） |
| 3 | 缺少证据文件（需先跑 evidence） |
| 4 | 灵犀无命中（需联网替补） |
| 5 | 证据接口失败 |
| 6 | 无任何依据（禁止出图） |
| 7 | 本技能编码未开通医学证据接口权限 |
| 8 | 有命中但相关性不足（需联网替补） |
| 9 | 未指定 --selected（需显式选择依据） |

## 交付边界与文字质量

依据表与图片是两份交付物，依据**不渲染进图片**。Prompt 已固定：每个标签单行、≤12 字、禁止副标题与重复伪文字、禁止参考文献与引用标注。

图片文字必须用 `inspect` 的 5 张 2 倍裁切图核对；实测分享预览是 1080×608 的 JPEG，会把残字糊掉。平台鉴权由发布时注入的 `scripts/auth.py` 负责，本仓库不保存任何密钥。
