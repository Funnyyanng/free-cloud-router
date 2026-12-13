# 接入与恢复

## 文件约定

下文的直接 CLI 和环境变量供已有项目使用。个人入口统一使用 fcr.py 与账号绑定，不使用全局凭证。每个任务使用固定目录。初始化后编辑以下文件。

- `task.py` 提供 `def run(shard)`。模块在云端加载。不要将私钥、令牌或连接串写进模块。更新代码后形成独立任务。
- `job.json` 示例为 `{"device":"gpu","allow_cpu_fallback":true,"seconds":900,"shards":[{"part":1},{"part":2}]}`。seconds 是每片云端最长运行秒数，范围 30 至 43200，平台限制可能更低。预留冷启动和输出时间。把同一批的小任务合并，减少频繁创建 Notebook。每片代码与参数压缩后 Base64 长度上限 90000，输出不超过 100 万 JSON 字符。
- `pool.json` 的 providers 顺序即优先级。先试全部同设备平台，再根据开关允许 GPU 降到 CPU。仅提交同一份代码能正确执行的目标。严禁自动把 TPU 当作 GPU。各平台依赖和数据需事先就绪。大数据集使用已授权的云端副本，将数据版本号或摘要写入 job.json 并在任务内核对。
- `.router/state.json` 保存单个在途任务与该目录的额度台账。每次预扣单片上限，明确拒绝才退款。配置多个目录或共用账号时无法全局核账，优先使用一个目录，按其他用途预留余量。勿复制或清空台账以复用额度。不要将任务目录提交到公开仓库。
- `.router/<任务摘要>/序号.json` 保存各分片结果，最终按输入顺序写入 `results.json`。任务摘要由代码和 job.json 决定。pool.json 中的资源顺序可调整，变更实际输入数据要同步更新 job.json。切换只发生在分片边界或确认提交被拒时。

## Kaggle

使用已登录的 Kaggle CLI 2.2.5 或兼容新版。用 `kaggle auth login` 在本机登录，切勿在聊天中粘贴 Token。若尚未创建过 Notebook，配置环境变量 KAGGLE_USERNAME 为本人的用户名。调度器从 `kaggle quota --format json` 读取加速器额度并保留 300 秒，CPU 不显示剩余小时，能否排队由提交结果决定。私有脚本禁用互联网。通过 providers 条目的 `"datasets":["owner/slug"]` 挂载获准访问的 Kaggle 数据。在脚本中读取 /kaggle/input。输出按唯一任务标识验证。保留远端私有 Notebook 方便追查。

## Google Colab

使用 Google 官方 google-colab-cli。已验证 0.8.1。先用对应账号运行 `colab usage` 和 `colab sessions`。同时使用多套环境时，确保调度进程可在 PATH 找到已授权的 colab，并让它使用同一私有配置目录。勿将 OAuth 凭证存入任务目录。不要使用 colab auth 或 drivemount 进行本机登录。

把 pool.json 的 colab 条目设为 enabled，并排在 Kaggle 之后。支持 CPU 和 GPU。通用模板中默认关闭 Colab。个人入口用 --providers colab 指定，旧项目可通过自己的启动器配置。每片先检查余额和活动会话。余额不可读、有其他活动会话或扣除 reserve_cu 后余额不足时跳过。默认预留 5 CU。不得购买额外 CU。

### 智能选卡

普通 GPU 任务仍按平台顺序尝试。到达 Colab 后，按显存、单片时限和余额筛选 T4、L4、A100、G4。参数写入 job.json，应用于同一任务的每个分片。以下是示例计时，实际使用时换成同类任务数据。

```json
{"device":"gpu","seconds":900,"min_vram_gib":16,"allowed_gpus":["L4","A100"],"gpu_policy":"economy","gpu_seconds":{"L4":600,"A100":180},"max_gpu_cu":8,"shards":[{"part":1}]}
```

- 默认 economy 按预计单片 CU 排序，fast 按预计运行时间排序，同速时优先节省 CU。gpu_seconds 为各卡单片预计秒数，缺失时用 seconds 保守估计，预计超时的卡跳过。未提供计时不推断加速比。
- 项目可自行指定同一工作负载的计时，例如 `"gpu_profile":{"units":1000,"ms_per_unit":{"T4":35,"L4":25}}`。卡型预计秒数等于单片单元数乘以每单元毫秒数再除以 1000。启用此项时只考虑有估时的卡，gpu_seconds 优先。任务规模、依赖或数据变化后重新测量，不从其他项目推断速度。
- min_vram_gib 指最低空闲显存。规划用量为 T4 14、L4 21、A100 37、G4 88 GiB，属于本地假设。设置正数后先在实例内检查实际空闲显存，不足则在任务执行前报错。指定显存或 allowed_gpus 时跳过当前无法保证这些条件的其他 GPU 平台。CPU 降级仍需单独开启。
- 预计 CU 按预计运行时间加 180 秒启动余量计算。T4、L4 参考测试时读数 1.32、2.73 CU/小时，A100、G4 暂按 12、9 估算。准入检查按完整时限加 180 秒，CPU、T4、L4、A100、G4 分别按 2、8、10、24、24 CU/小时预留。max_gpu_cu 可额外限制每片 Colab GPU 的准入估算。这些本地参数都无法保证实际消耗上限。以平台实时计量为准。
- plan 显示候选顺序及本次首选卡。只在明确拒绝分配时换卡，并重新查余额和活动会话。连接超时、结果不明或任务报错均不自动切卡重投。分片记录中的 gpu 是申请的卡型。需要实测型号时在任务中采集 nvidia-smi 输出。

每片用 colab run -s 唯一名称 执行并自动释放，只发送本片代码和参数。该调用同步等待，--wait 不能中断已提交的分片。避免同时从多个目录提交。若提交或释放不明，检查 colab sessions 与 colab log -s 任务名，只能停止本次创建的同名实例。确知已释放且结果不可恢复时再按故障处理步骤 resolve。不得使用 stop --all。

## Modal 与 SSH

两个模板入口默认关闭。只能在用户已确认所属账户和计费边界后启用。三个条件同时满足才允许调度。

- 设置 `enabled` 与 `free_only_confirmed` 为布尔值 true。该声明由用户确认，脚本无法代替服务商验证账单。
- 设置 `until` 为真实免费到期时刻，使用带时区的 ISO 8601 日期。至少留出执行上限和 120 秒缓冲。
- 设置 `seconds_cap` 为本期独享的保守秒数。手动换期前重新核实实际余额。不同硬件价格可能不同，建议每个入口只配置一种设备。不要根据宣传的赠送额度自动推算实时余额。

Modal 使用安装了 modal Python SDK 的解释器，已验证接口版本 1.7.0。要求已登录、有同名 app、平台端已确认无法产生自付费用。若不能设置有效的零自付限制，保持关闭。默认启动无外网的 Python 3.12 Debian slim Sandbox，1 CPU、2048 MiB、可选 T4，不预装数据科学组件。由 SDK 进行身份验证。核对 [预算](https://modal.com/docs/guide/budgets) 和 [用量](https://modal.com/docs/guide/billing)。

SSH 仅连接已存在、允许批处理且计算、磁盘、流量均在免费范围内的主机。host 填本地已验证的 SSH 别名，需要免交互认证、python3 和 GNU timeout，GPU 主机另需 nvidia-smi。远端保留 ~/.free-cloud-router 下每次运行的脚本、out、err 和 rc，注意磁盘余量。不会购买、创建或释放机器。仅有网页版 Notebook 的平台不能直接当 SSH 使用。

## 故障处理

检查 `status` 的 active.name 和 ref，在原平台核实。Kaggle 运行 `kaggle kernels status <ref>`，Modal 在原工作区查 Sandbox，SSH 查看对应目录的 rc。网络错误或输出未就绪先重跑原命令取回，切勿直接重投。仅在确认任务未被接收或已经结束且结果无法取回时运行 `python3.12 scripts/fcr.py resolve 任务名 --confirmed-inactive <active.name>`（旧项目用 router.py 并传入目录），然后重新运行。resolve 不会取消远端作业。重试窗口只在本机进程存活时有效。所有平台都无余额时暂停，不购买额度。

## ModelScope 魔搭免费 Notebook

使用魔搭官网「我的 Notebook」的免费实例。官网登录与 ms whoami 是两种独立状态。单纯运行 Notebook 无需提供 Hub API Token。不要选择云账号授权实例或按量付费资源。

1. 在浏览器确认免费机型、剩余可运行时长和环境，核对任务可使用的数据及依赖。仅在确认后按上文设置临时额度，填写真实的 until 和 seconds_cap，CPU 实例只填 cpu。如需魔搭优先，移至 providers 首位。
2. 添加 `--notebook` 参数执行 doctor 和 run。没有此参数时新任务跳过该入口，避免无人值守时被交互网页阻塞。只在浏览器可用且能操作免费实例时使用此模式。
3. 收到 open_free_notebook，打开当前免费实例，在官方 Jupyter 页面上传指定的 .ipynb，检查代码并运行一次。用页面下载以 fcr- 开头的 JSON。禁止采集会话凭据、自动保活或调用未公开接口。
4. 用 `python3 scripts/router.py run <目录> --execute --notebook --import-result <下载的JSON>` 合并并继续。如额度将尽，去掉 --notebook 即可把后续分片交给其他平台。无法确定执行状态时只恢复原任务。此模式需要浏览器配合，不能仅靠本机后台进程启动网页实例。运行结束后释放本次新开的空闲实例，勿关闭用户原有任务。
