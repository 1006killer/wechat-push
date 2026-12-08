# AI 日报 → 微信

每天北京时间早上 8 点，GitHub 自动开一台机器：抓 22 个 AI 资讯源 → 过滤去重排序 → 生成中文 Markdown 日报 → 推到你微信。

电脑不用开机，不用买服务器，公开仓库完全免费。

---

## 三步跑起来

### 第 1 步：选一条推送通道，拿到 key

三条任选一条，配一条就能收到。

**A. Server酱（最省事，推荐先试这条）**

1. 打开 <https://sct.ftqq.com>
2. 微信扫码登录
3. 复制页面上的 **SendKey**，形如 `SCT123456Txxxxxxxx`
4. 微信里关注「方糖」服务号（不关注收不到）

免费额度每天 5 条，日报一天一条，够用。

**B. PushPlus（支持 markdown 排版更好看）**

1. 打开 <https://www.pushplus.plus>，微信扫码登录
2. 进「一对一推送」→ 复制 **token**
3. 关注它的公众号

**C. 企业微信群机器人（不限量，但在企业微信 App 里看）**

1. 企业微信里建一个只有自己的群
2. 群设置 → 群机器人 → 添加 → 复制 **Webhook 地址**（形如 `https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx`）

> 企业微信 markdown 单条上限 4096 字节，脚本会自动分块续发，不用管。

### 第 2 步：推到 GitHub

```bash
cd ai-daily-push
git init
git add .
git commit -m "AI 日报推送"
git branch -M main
git remote add origin https://github.com/<你的账号>/<仓库名>.git
git push -u origin main
```

### 第 3 步：配 Secret

仓库页面 → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**

| Name | Value |
|---|---|
| `SCT_KEY` | 第 1 步拿的 SendKey |
| `PUSHPLUS_TOKEN` | 或者这个 |
| `WECOM_WEBHOOK` | 或者这个 |

**只配你要用的那一条**，没配的通道脚本会自动跳过。

然后去 **Actions** 标签 → 左边选「AI 日报 → 微信」→ 右边 **Run workflow** 手动跑一次，确认能收到。

---

## 本地先试一遍（不推微信）

```bash
pip install lxml
python ai_daily_push.py --dry-run
```

生成的日报在 `out/ai-daily-*.md`，同时打印到屏幕。这一步不联网推送，纯粹看看内容质量。

本地真推：

```bash
# macOS / Linux
export SCT_KEY=SCTxxxxxxxx
python ai_daily_push.py
```

```powershell
# Windows PowerShell
$env:SCT_KEY="SCTxxxxxxxx"
python ai_daily_push.py
```

也可以复制 `config.example.json` 为 `config.json` 直接填（已在 `.gitignore` 里，不会进仓库）。

---

## 常用命令

```bash
python ai_daily_push.py --dry-run              # 只生成不推
python ai_daily_push.py --hours 48 --top 30    # 时间窗 48 小时 / 最多 30 条
python ai_daily_push.py --channel sct          # 只推 Server酱
python ai_daily_push.py --list-sources         # 查看全部资讯源
```

---

## 想改什么，改哪里

| 想改 | 位置 |
|---|---|
| 推送时间 | `.github/workflows/ai-daily.yml` 里的 `cron`，UTC = 北京时间 − 8 |
| 推送条数 / 时间窗 | workflow 里的 `--hours 26 --top 22` |
| 资讯源 | `ai_daily_push.py` 的 `SOURCES` 列表 |
| 单源条数上限 | 源里的 `per_cap` |
| 某源放宽时间窗 | 源里的 `win`（小时）；大厂博客更新慢，已设 96 |
| 中文源 AI 关键词 | `CN_AI_KEYWORDS` |

cron 对照：

| 想要 | 写法 |
|---|---|
| 北京 08:00 | `0 0 * * *` |
| 北京 07:30 | `30 23 * * *` |
| 北京 08:00 和 20:00 | 两行：`0 0 * * *` 和 `0 12 * * *` |

---

## 覆盖的资讯源（22 个，实测可用）

**官方**：OpenAI、Google DeepMind、Google AI、HuggingFace Blog
**论文**：HF Daily Papers、arXiv cs.AI、arXiv cs.CL、BAIR
**社区**：Hacker News（AI 关键词，80 分以上）、GitHub Trending（AI 过滤）、Simon Willison
**行业**：TechCrunch AI、The Decoder、VentureBeat AI、MIT Tech Review、Wired AI、Import AI、Ars Technica
**中文**：量子位、InfoQ 中文、Solidot、雷锋网

---

## 已知限制

1. **GitHub 定时不是准点**，高峰期可能延后几分钟到半小时，属正常。
2. **私有仓库连续 60 天没提交**，定时任务会被 GitHub 自动停用，得手动唤醒。公开仓库无此问题。
3. **抓取从 GitHub 美国机房发起**：国外源顺畅，国内源（量子位 / InfoQ / Solidot）偶发超时。脚本单源容错，挂一个不影响整体。
4. **机器之心、36 氪的 RSS 已被反爬拦成 HTML**，没有收录。想加得另找路子（RSSHub 自建之类）。
5. **论文排序按 HF 的 upvote + 提交时间**，不等于「重大突破」。

---

## 和 ClawBot 是什么关系

微信 ClawBot 是官方插件，作用是把你自己机器上跑的 **OpenClaw** 接进微信聊天窗口。要点：

- 它是**你去问它**——发消息，它在你的机器上执行，回结果。
- 它要求有一台**常驻在线**的 OpenClaw 实例。GitHub Actions 是跑完就销毁的临时容器，扛不住这个。
- 安装命令（在装了 OpenClaw 的机器上执行，然后回微信插件页点「启用」扫码）：

  ```bash
  npx -y @tencent-weixin/openclaw-weixin-cli@latest install
  ```

- 目前是灰度放量，且只支持个人微信（不支持企业微信环境直接用）。

**这个项目走的是另一条路：它定时来找你。** 不需要常驻服务，纯推送。两者可以并存：

- 想让 AI 每天主动汇报 AI 圈发生了什么 → 用这个
- 想在微信里随时追问、让它动手干活 → 装 ClawBot + OpenClaw

真要两个都要：可以让 OpenClaw 每天读 Actions 产出的 md 再自己总结一遍，或者直接给 OpenClaw 配个 cron 让它自己抓——代价是那台机器得一直开着。
