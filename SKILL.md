---
name: free-cloud-router
description: 通用计算与云端调度。帮助用户用自己的账号连接 Kaggle、Google Colab 和 Modal，完成安装、登录检查和按任务隔离。适用于 Python 批处理、数据清洗、模拟、模型计算、免费算力查询、GPU 选卡、断点续跑、Google Drive CloudJobs 文件交接。任务可能超出本机资源或用户希望节省额度时主动评估。
---

# 通用计算与云端调度

先确认任务、数据可离开的范围、预算、依赖及运行时。不要执行来源不明的代码。只使用本人获准使用的资源，不购买额度，不切换身份绕过限制。涉及账号操作时先读[个人登录与隔离](references/accounts.md)。

## 默认入口

以下命令中的 fcr 代表本目录下 `python3.12 scripts/fcr.py`，在其他目录运行时使用脚本绝对路径。每个操作系统用户使用自己的客户端和任务目录。首次本地运行无需注册。脚本不会自行获得用户授权。

1. 用 `fcr check` 核对绑定。缺失时只安装用户需要的平台客户端。让用户在自己的终端和官方授权页面完成交互登录，绝不索取、记录或转发验证码、密钥和令牌。身份不匹配就停止，禁止改用其他账号或退回全局客户端。
2. 先找已有任务。用 `fcr init demo` 创建仅本机任务，或在用户允许的情况下用 `fcr init demo --providers kaggle colab` 指定已绑定平台。使用小写英文开头的独立任务名。每个任务的 task.py、job.json 和 pool.json 位于用户主目录下的 .free-cloud-router/jobs/任务名/，只修改本次任务。
3. 将任务写成单文件 task.py 的 run(shard)，返回有限 JSON。CLOUD_DEVICE 给出实际 cpu、gpu 或 tpu。job.json 设置 device、每片最长 seconds、每片估时 estimated_seconds、version 和 shards。修改输入时更新版本。敏感任务设置 local_only 为 true。执行前检查依赖和输入，详见[平台约定](references/providers.md)。
4. 用 `fcr auto demo` 预演。小型 CPU 任务和未知估时默认留在本机。用户允许云端时加 --allow-cloud，估计串行总时长超过 600 秒或需 GPU、TPU 时优先使用选定平台。明确要求远程时用 `fcr doctor demo` 和 `fcr run demo` 查询、预演，会访问外部平台。实际执行需要附加 --execute，按任务限制 --max-shards 和 --wait。凭证目录与任务分开，但本地 Python 进程没有操作系统沙箱，务必先审阅。
5. 用 `fcr status demo` 检查进度。恢复时重复原命令，先处理在途分片。结果不明时不重投。退出码 0 表示预演成功或完成，1 为错误，2 为在途或需确认，3 为无资源，4 为达到批次上限。确认 done 和 results.json 后才报告完成。报告执行位置、进度、计量依据和未验证项。
6. 用户需要轻量后台队列或云盘文件交接时阅读[CloudJobs](references/drive.md)。默认入口以任务名替代文档中的目录。每个人在自己的 Drive 部署，不从其他用户借用目录或脚本。云端只接收内置数据操作，不执行上传程序。

## 已有项目兼容

已有工作区明确指定本地启动器或任务不在个人托管目录时，按该项目约定处理原任务，避免改变其身份和断点。高级入口 `python3 scripts/router.py` 使用当前环境的客户端和文件路径，适用于已配置的 SSH、ModelScope 或旧任务。该入口不提供 fcr 的账号绑定检查，不得用于绕过认证失败。不要把原始启动器、凭证、私人账号信息或任务目录装进分发包。
