# 模型 Token 成本对比（2026-11-12）

比较口径：**OpenCode Console**，每 100 万 Token，美元；假定所有输入为普通未缓存输入；单次上下文 ≤ 272K Token。

| 模型 | 输入 | 输出 | 注意 |
|---|---:|---:|---|
| DeepSeek V4.1 Flash Free (`opencode/deepseek-v4.1-flash-free`) | $0 | $0 | 限时免费、受限流和可用性影响，不是永久 SLA |
| GPT-6 Luna (`opencode/gpt-6-luna`) | $0.10 | $0.50 | 通过 OpenCode Console 使用时另行按量计费 |
| DeepSeek V4.1 Flash 普通付费 (`opencode/deepseek-v4.1-flash`) | $0.30 | $1.20 | OpenCode Console 非订阅优惠价格 |

**以 30,000 输入、6,000 输出 Token 为例：**

- DeepSeek Free：$0
- GPT-6 Luna：30,000/1,000,000 × $0.10 + 6,000/1,000,000 × $0.50 = **$0.0060**
- DeepSeek Flash 普通付费：30,000/1,000,000 × $0.30 + 6,000/1,000,000 × $1.20 = **$0.0162**

**注意**：

1. 同一篇访谈可能产生多次调用：长文本分段摘要、编辑成稿的 Token 均应计入总消耗。
2. 缓存读取折扣、额外隐藏推理输出和大于 272K Token 的 GPT-6 Luna 请求可能改变实际费用。
3. OpenCode Go 订阅、DeepSeek 官方 API、OpenAI 官方 API 的定价渠道不同，不应混为一谈。
4. 使用 ChatGPT Plus 或 Google AI Pro 的订阅额度不会自动抵扣 OpenCode Console 的 Luna 付费调用。
5. 当前工作流不自动切换到付费模型。若要主动试用付费 Luna，请先确认 OpenCode Console 计费账号和额度。

**官方来源**（可能调整，以打开页面时为准）：

- https://opencode.ai/docs/console/models/
- https://opencode.ai/docs/models/
- https://openai.com/index/introducing-gpt-6-sol-and-luna/

用法：`py -3 cost_compare.py --input 30000 --output 6000`
