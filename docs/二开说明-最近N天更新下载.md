# DouK-Downloader（TikTokDownloader）二开说明：账号最近 N 天更新下载

## 改动目标

原版交互模式下"批量下载账号作品"只能下载账号**全部**作品（逐页翻完），账号多时耗时极长。
本次二开新增：**进入账号作品下载模式时，可选择只获取"最近 N 天更新"的作品（默认 3 天）**。
请求层面只翻最近几页就提前停止，配合日期过滤仅下载新作品，批量获取多账号最新视频速度大幅提升。

## 修改文件（仅 1 个）

`source/src/application/main_terminal.py`（已适配官方 master(5.8)；最初基于 5.7 标签开发）

### 改动点

1. **新增 `_inquire_recent_earliest()` 方法**：进入"批量下载账号作品(抖音/TikTok)"模式时先询问下载范围：
   - `1. 全部作品` —— 原有行为不变；
   - `2. 最近更新的作品` —— 追问天数（直接回车默认 3 天），生成最早发布日期 `YYYY/MM/DD`。
2. **抖音/TikTok 两条交互入口**（`account_acquisition_interactive` / `_tiktok`）都会先调用该方法，并把结果向下传递。
3. **三种账号来源全部支持**：配置文件 accounts_urls 批量模式、手动输入链接、文本文档读取，均把 `earliest` 透传到 `deal_account_detail`。
4. **批量模式下交互选择的天数优先于**配置文件中单个账号的 `earliest` 设置。
5. `from datetime import timedelta` 导入。

## 为什么只改入口就够了（原有机制）

- **接口层** `src/interface/account.py` 的 `Account` 类原生支持 `earliest` 参数：
  - 请求翻页时 `early_stop()` 回调检测到当前页作品早于 `earliest` 即停止请求 —— **这就是"请求上只获取最近三天内容"的提速来源**；
  - `earliest` 接受 `YYYY/MM/DD` 字符串或天数（整数 = 今天往前 N 天）。
- **提取层** `src/extract/extractor.py` 会按 `earliest <= 发布时间 <= latest` 过滤作品，只有范围内的新作品进入下载队列。

## 使用方法

```bash
cd E:\DouK-Downloader_V5.7_Windows_X64\source
python main.py        # 交互终端模式（需 Python 3.12+，先 pip install -r requirements.txt）
```

进入"批量下载账号作品(抖音)" → 选择 `2. 最近更新的作品` → 回车默认 3 天（或输入自定义天数）→ 再选账号来源。
TikTok 模式同样生效。程序日志会打印"本次将获取最近 3 天内更新的作品，最早发布日期: 2026/12/26"。

## 注意事项

- 提速效果取决于账号更新频率：更新少的账号第 1~2 页就会提前停止；长期未更新的账号甚至 1 页即停。
- **提前停止翻页仅对“发布作品(post)”标签页生效**：收藏夹(favorite)数据不按发布时间排序，无法安全提前停止，仅下载阶段按日期过滤；配置了 `tab: "favorite"` 的账号在批量模式下会有日志提示。
- `latest` 默认为今天，无需设置；如只要某天之前的内容仍可在配置文件里给单个账号写 `earliest`/`latest`。
- 安装依赖时 `rookiepy`（浏览器 Cookie 读取，可选）在本机编译失败，不影响核心功能；如需该功能单独处理。
- 通过命令行参数(`run_command`)脚本化运行时，本功能跳过交互询问（保持原有脚本参数顺序），下载范围默认为“全部作品”。
- 原 `main.exe`（打包版）为编译产物，无法热改；二开版本请用源码方式运行。
