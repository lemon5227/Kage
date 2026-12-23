# 主视频 1：做错 → 教一次 → 新题做对

- 时长 37 秒；无旁白，静音也能看懂；字幕烧进画面。
- 字幕文件：[英文](launch-video-1.en.srt)、[中文](launch-video-1.zh.srt)。X 用英文版，小红书 / B 站 / 知乎用中文版。
- 画幅：X、B 站用 16:9（1920×1080）；小红书另裁 3:4（1080×1440），计算器居中，字幕放下方。
- 画面来源：真实运行 `scripts/demo/g0_demo.py`（完整流程见 [演示说明](../report/demo-g0.md)）。

## 分镜

| # | 时间 | 画面 | 英文字幕 | 中文字幕 | 角标 |
|---|---|---|---|---|---|
| 1 | 0:00–0:03.5 | 直接从错误结果开始：计算器特写，显示 **96**；上方大字 `(15 + 27) × 3` | This local 4B model just got (15 + 27) × 3 wrong. | 本地 4B 模型把 (15 + 27) × 3 算错了。 | Student: 4B, runs on this Mac / 学生：4B，本机运行 |
| 2 | 0:03.5–0:07.5 | 回放按键，底部逐个亮起 `15 + 27 × 3 =`；`27 × 3` 标红 | It typed straight through. Calculator multiplied first: 96, not 126. | 它一路按下去，计算器先算了乘法：得 96，应为 126。 | 加速时标倍数，如 4× |
| 3 | 0:07.5–0:10 | 左边失败的按键记录滑向右边的老师卡片 | A teacher model looks at the failure. | 老师模型查看这次失败。 | Teacher: DeepSeek, cloud / 老师：DeepSeek，云端 |
| 4 | 0:10–0:15 | 老师规则原文出现，高亮 `press Equals` 一句 | It writes one rule: finish the group, press Equals, then go on. | 它写下一条规则：先算完括号，按等号，再继续。 | 无 |
| 5 | 0:15–0:18 | 计算器清零；大字换成 `(9 + 6) × 4`，规则卡缩小停在题目旁 | Now a different problem, with the rule beside it. | 换一道题，把规则放在旁边。 | 无 |
| 6 | 0:18–0:22 | 学生的计划原文，高亮 `(9 + 6) = 15` | It plans first: get 15, then multiply by 4. | 它先写计划：算出 15，再乘 4。 | 无 |
| 7 | 0:22–0:27 | 按键逐个亮起 `9 + 6 =`，停半秒显示 15，再 `× 4 =`；**60** 出现后打勾 | Equals first. Then × 4. The answer is 60. Correct. | 先按等号，再乘 4，得 60。做对了。 | 加速时标倍数 |
| 8 | 0:27–0:33.5 | 数据卡，三根横条依次长出（见下） | Then we tested 10 new problems, 3 runs each. | 我们又测了 10 道新题，每题 3 次。 | Separate pre-registered test / 另一次预注册测试 |
| 9 | 0:33.5–0:37 | Kage 标志、仓库地址；背景是最后的 60 | Kage: teach it once. Open source. | Kage：教它一次。开源。 | 无 |

### 第 8 镜数据卡

| 英文 | 中文 | 数字 |
|---|---|---|
| No rule | 没有规则 | 1/30 |
| Rule beside the task | 规则放在题目旁 | 19/30 |
| Rule + plan first | 规则 + 先写计划 | **23/30** |

三行都要保留。只写 1 → 23 会把“先写计划”的作用也算给规则；不给规则、只要求写计划也有 12/30。
出处：`evidence/reports/g0-confirm/README.md`。

## 录制要求

1. 运行 `KAGE_CTX=16384 python scripts/demo/g0_demo.py`，约 3–4 分钟，老师调用约 $0.0004。
2. 脚本在后台操作计算器，录制时要让计算器窗口露在最前。关掉通知，桌面不留私人内容。
3. 第 1–7 镜必须来自**同一次运行**，规则、计划、按键都用那次的原文，不能重写。字幕按 10-24 的实录写成；若新录的内容不同，改字幕。
4. 学生偶尔第一次就做对，脚本最多试 3 次。用了几次，在回复里写明；若 3 次都对，脚本会改用旧规则，那次不能用于第 3–4 镜。
5. 第 3 步也可能做错。重录可以，但要在回复里写“录了 N 次”。
6. 可以剪掉等待、可以加速，但加速处要有倍数角标。

## 配套推文

首条（附英文版视频）：

> My local 4B agent got this Mac task wrong. A teacher model wrote it one rule. Then it solved a different one.
>
> 10 new problems, 3 runs each:
> no rule 1/30
> rule beside the task 19/30
> rule + plan first 23/30
>
> Open source 👇

回复 1（方法与限制）：

> How it works: the 4B student runs on my Mac and presses real Calculator buttons through the Accessibility API. The teacher is DeepSeek, in the cloud. A checker reads the display, so "done" doesn't count unless the answer is right.
>
> The clip took N recordings. Waiting is cut.

回复 2（失败案例）：

> What went wrong: with the rule beside the task, the model also used it where it shouldn't. On problems like 8 + 7 × 6 it dropped from 18/18 to 8/12.
>
> And the same rule in the system prompt only got 6/30.

回复 3：仓库链接 + 论文链接。

## 不能写的话

- “100% local”：老师在云端。
- “it learned permanently”：这里的规则是放在提示里的，没有改模型权重。
- “can't use Calculator”：它只是这类带括号的题常错。
