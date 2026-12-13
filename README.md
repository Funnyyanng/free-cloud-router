# Free Cloud Router

在 Codex 里用自己的账号运行可续跑的 Python 任务。你可以先在本机验证代码，再选择 Kaggle 或 Google Colab。也可以单独在自己的 Google Drive 部署轻量队列。

**默认只在本机运行。** 仓库不提供共享账号、算力或云盘。各平台的实际可用机型、余额和费用取决于你的账号。工具不会购买额度，预算估计不能保证零费用。

[个人认证](references/accounts.md) · [GPU 选卡与恢复](references/providers.md) · [Drive 队列](references/drive.md) · [Codex 使用说明](SKILL.md)

## 1. 安装并离线试跑

推荐 Python 3.12 和 Git。以下命令适用于 macOS 和 Linux。如果目标目录已有安装，请先检查原有内容，避免覆盖。Windows 可尝试用 `py -3.12` 替代 `python3.12`，尚未实机验证。

```sh
mkdir -p "$HOME/.agents/skills"
git clone https://github.com/Funnyyanng/free-cloud-router.git "$HOME/.agents/skills/free-cloud-router"
cd "$HOME/.agents/skills/free-cloud-router"
python3.12 scripts/fcr.py init demo
python3.12 scripts/fcr.py auto demo --execute
python3.12 scripts/fcr.py status demo
```

看到 `completed` 为 3、`remaining` 为 0，即已跑完统计、文本和 SHA-256 三个示例。执行完成时 `done` 事件的 `file` 字段指向结果文件，位置为 `~/.free-cloud-router/jobs/demo/.router/<任务摘要>/results.json`。重复执行相同命令会复用已完成的分片。

打开新的 Codex 会话后可以直接这样说。

> 用 $free-cloud-router 把我的数据清洗任务按月份拆分，先在本机跑一个月。只向我报告结果和其余月份的预计耗时，暂时不要上传数据。

## 2. 每个人连接自己的账号

仅本机使用可以跳过这一步。以下示例选择 Kaggle 和 Colab。如果只需要一家，保留对应的平台名和登录命令即可。在自己的交互式终端运行，按官方客户端提示授权。核对用户名或邮箱后，输入 `y` 确认绑定。

```sh
python3.12 scripts/fcr.py setup kaggle colab
python3.12 scripts/fcr.py login kaggle
python3.12 scripts/fcr.py login colab
python3.12 scripts/fcr.py check
```

| 平台 | 身份核对 | 使用条件 |
| --- | --- | --- |
| Kaggle | Kaggle 用户名 | 私有脚本，默认关闭互联网。数据集需另有权限 |
| Colab | Google 邮箱 | 需要系统钥匙串。按显存、时限和预计计算单元选择可用 GPU |
| Google Drive | 自己的 Google 账号和 Apps Script 项目 | 单独安装并授权。无需连接 Kaggle 或 Colab |

每人使用独立的操作系统账号。客户端和任务位于各自的 `~/.free-cloud-router/`。官方客户端可能将凭证保存在该目录或系统钥匙串中。**不要分享这个目录，也不要在聊天、Issue 或代码中粘贴凭证。** 账号变化时，旧任务的远端提交会被阻止。`disconnect kaggle` 仅解除本地绑定，撤销令牌请到平台账号页操作。

## 3. 预演、执行与恢复

使用新任务名并指定允许的平台。登录不会给原来的纯本地任务追加云端权限。

```sh
python3.12 scripts/fcr.py init experiment --providers kaggle colab
python3.12 scripts/fcr.py doctor experiment
python3.12 scripts/fcr.py run experiment
```

在初始化输出的目录中编辑 `task.py` 的 `run(shard)` 和 `job.json` 的分片列表。依赖和大数据集需在目标环境准备好。`doctor` 和 `run` 会联系平台，以上命令不会启动计算。先检查数据权限、代码、额度和预演结果，再选择一种执行方式。

| 目标 | 在技能目录运行 |
| --- | --- |
| 只在本机执行 CPU 任务 | `python3.12 scripts/fcr.py auto experiment --execute` |
| 允许自动选择本机或云端 | `python3.12 scripts/fcr.py auto experiment --allow-cloud --execute` |
| 明确提交云端，先跑一片 | `python3.12 scripts/fcr.py run experiment --execute --max-shards 1` |
| 查看进度 | `python3.12 scripts/fcr.py status experiment` |

自动模式下，允许云端后，GPU、TPU 或预计串行超过 600 秒的 CPU 任务会尝试云端。设置 `"local_only": true` 可限制调度范围。工具会发送任务代码和分片参数到所选平台。本机 Python 进程有当前用户的文件访问能力，只运行可信代码。

达到分片上限时退出码为 4。重复执行可续跑。远端结果不明时请先查状态，避免重复提交。跨平台 Python 调度需要运行协调进程，关闭电脑后不会自动派发下一片。

## 4. 可选的 Google Drive 队列

将 [CloudJobs.gs](assets/CloudJobs.gs) 复制到自己新建的私有 Apps Script 项目，审阅 Drive 全盘权限和后台运行权限后，再决定是否运行 `install`。每 15 分钟处理一份请求的最多 8 个分片。支持数值统计、文本统计、SHA-256，可在电脑关机时继续处理已上传的请求。该队列不执行任意 Python，也不会替你启动 GPU。详细步骤见[文件交接指南](references/drive.md)。

## 从 v0.1.0 升级

在安装目录运行 `git pull --ff-only`，然后用 `python3.12 scripts/fcr.py check` 检查 Kaggle 和 Colab。旧任务会保留已完成的分片。已移除的平台不再参与调度，若仍有该平台的在途记录，请先在原平台核对执行结果，避免重复提交。升级不会撤销原有授权或清除客户端凭证。

## 离线自检

```sh
python3.12 -B -m unittest discover -s scripts -p 'test_*.py'
```

测试使用模拟身份和临时目录，不需要云端登录。真实登录和算力额度需在各自账号中核实。遇到问题时，只提供去除私人信息后的错误摘要。
