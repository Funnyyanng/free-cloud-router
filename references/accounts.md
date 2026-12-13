# 个人登录与隔离

## 第一次使用

在已安装的技能目录运行命令。推荐 Python 3.12。云端安装器支持 3.12 至 3.14，优先用已安装的 uv，没有 uv 时使用标准 venv 和 pip。安装只需选用的平台，可再次运行增加平台。先在本机试跑，无需任何云账号。

```sh
python3.12 scripts/fcr.py init local-demo
python3.12 scripts/fcr.py auto local-demo --execute
python3.12 scripts/fcr.py status local-demo
```

以 Kaggle 为例，在自己的交互式终端完成授权。不要把验证码发进对话。确认所显示的账号，再按 y 绑定。

```sh
python3.12 scripts/fcr.py setup kaggle
python3.12 scripts/fcr.py login kaggle
python3.12 scripts/fcr.py check kaggle
python3.12 scripts/fcr.py init example --providers kaggle
python3.12 scripts/fcr.py doctor example
python3.12 scripts/fcr.py run example
```

最后一条只做预演。确认 task.py 和 job.json 可发到该平台后，给 run 命令加 --execute。任务目录出现在 init 输出中。Windows 可使用 py -3.12 代替 python3.12，未实测的系统请先试跑本地示例。

## 各平台

| 平台 | 绑定流程 | 约束 |
|---|---|---|
| Kaggle | setup kaggle 后 login kaggle，调用 [Kaggle CLI](https://github.com/Kaggle/kaggle-cli/blob/main/skills/references/auth.md) 的浏览器授权 | 使用个人账号。根据官方页面确认所需权限。提交前核对当前用户名，脚本为私有且关闭互联网 |
| Colab | setup colab 后 login colab，调用 [Google Colab CLI](https://github.com/googlecolab/google-colab-cli) 的 usage 触发授权 | Google 可能申请身份、云平台、Colab 和 Drive 文件权限。在官方页面审查范围。授权码只输入本机 CLI。需要可用的系统钥匙串和可确认的邮箱 |
| Modal | setup modal 后 login modal，调用 [Modal CLI](https://modal.com/docs/reference/cli/token) 创建个人工作区令牌 | 绑定核对的是工作区。即使绑定成功也默认关闭计算。先确认零自付限制并配置已有应用、有效期和秒数上限 |
| Google Drive | 另行在自己的 Apps Script 项目安装 CloudJobs | 无需作者的客户端、云盘或密钥。需要另行审核 Drive 与后台运行权限 |

## 隔离、断开和换人

- 每人使用独立操作系统账号。不要让多人共用同一系统登录，即使使用不同浏览器账号。Colab 官方客户端可能复用该系统用户已有的钥匙串条目。若确认页显示了其他人，拒绝绑定并切换到自己的系统账号。
- 当前用户的 .free-cloud-router 目录下，venv 保存客户端，auth 为官方客户端提供独立配置目录，accounts.json 记录身份摘要与随机绑定标识，jobs 保存任务、绑定标识和断点。官方客户端可能在 auth 中保存可复用的凭证。不要共享、同步或提交整个目录。跨电脑只转移审阅过的任务代码和必要数据。
- fcr 启动云任务前检查本次已启用平台的绑定。身份不一致、令牌过期、客户端不可用或无权限会阻止提交。check 仅核对登录身份，不证明额度可用。完成身份核对后，调度期间不要切换账号。不要在任务代码中访问私有客户端目录。
- 先结清当前任务，再用 `python3.12 scripts/fcr.py disconnect kaggle` 解除绑定。该操作不会撤销官方会话、删除数据或取消计算。需要撤权时，分别在 Kaggle、Google 或 Modal 官方账号页撤销对应应用或令牌。Colab 的 logout 可能影响同一操作系统用户的其他 Colab CLI 会话。重新绑定后新建任务，旧任务可查状态，不能直接沿用旧绑定发起新的远端执行。
- 仅已有项目使用底层 router.py。它不识别个人绑定，不要直接用它打开 .free-cloud-router/jobs 内的托管任务。
