# CloudJobs 私有文件交接

以下 fcr 代表技能根目录下的 `python3.12 scripts/fcr.py`。示例使用任务名 text-demo。

- 在已授权的 Google Drive 内寻找同名私有根目录和 CloudJobs 脚本。已有部署直接使用。安装新实例时只在用户确认 Drive 全盘读写删除和离线运行权限后，把 assets/CloudJobs.gs 放入独立 Apps Script 项目，运行 install。脚本首次创建独立目录并绑定 ID，若已有同名目录则停止。保持脚本、目录和文件私有。不要把个人目录 ID 或凭证写入通用脚本。
- 每个请求用 project 隔离，只接受小写字母开头、至多 48 位的小写字母、数字和连字符。单独设置 version 区分输入版本。用 `fcr init text-demo` 建立任务，保留内置 task.py，确认该数据允许上传后，在 job.json 显式设置 local_only 为 false。device 必须为 cpu。
- shards 中每项为 `{"op":"text","text":"hello"}`、`{"op":"sha256","text":"abc"}` 或 `{"op":"stats","values":[1,2,3]}`。单项统计接受 1 至 10000 个有限数值，绝对值不超过 9007199254740991。文本按 Unicode 码点、UTF-8 字节和换行符统计。每单最多 256 项，整个请求不超过 2000000 字节。
- `fcr package text-demo` 生成已验证的 <摘要>.job.json，仅包含 schema、project、version、shards。通过已授权的 Drive 浏览器或挂载目录把原始文件放入 CloudJobs/inbox，不要重新格式化或覆盖同名文件。package 只在本机准备文件。摘要是原始 UTF-8 的 SHA-256。查看根目录 status.json 或具体项目输出后再决定是否补交。
- 每 15 分钟处理一份请求的最多 8 项，空闲时只更新状态。进度保存在 projects/<项目>/checkpoints，完成后输入移至 done，结果为 outputs/<摘要>.result.json。同一输入重复提交时复用已有输出，非法输入进入 failed。脚本串行运行，长队列可能需要多轮。tick 手动处理一轮，audit 核验，pause 暂停定时器，install 恢复。
- 下载对应项目的结果后用 `fcr receive text-demo --receipt <结果文件>`，按原始参数、项目、摘要、顺序和内容核验后保存在 .handoff/<项目>/。此轻量模式也会在本机复算验收。不要用该入口传输机密、执行 Python 或领取 GPU。Drive 权限由用户账号提供，分区仅隔离文件名和进度，不提供多租户安全边界。

## 已挂载云盘

仅在用户指定或已核对的私有同步目录可见时运行 `fcr drive text-demo --drive-root <CloudJobs绝对路径>`。默认只查收，已有结果时校验并归档到本机。返回 ready_to_stage 表示当前目录尚未见到该请求。在已确认允许上传的情况下追加 --execute 将请求放入同步目录。staged_for_sync 只代表写入本机挂载点。queued 和 awaiting_output_sync 均尚待确认，退出码 2。此后用不带 --execute 的命令查收，避免同步延迟时重投。只有 verified 才表示已回收合格结果。未安装 Drive 同步客户端时按前文使用网页交接。
