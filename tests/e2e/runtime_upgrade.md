# 运行环境升级验收

## 签到客户端启动（#12）

- 从同步入口创建 UserSigner，检查无运行中事件循环时能启动协程，传入的外部循环仍可复用。
- 在后端运行中的事件循环内通过执行器创建真实签到客户端，覆盖开启和关闭更新两种模式。旧版 loop 参数或属性、嵌套运行循环、会话无法打开或关闭都应使验收失败。
- 只使用临时目录和内存会话，不连接 Telegram。检查 runtime-upgrade.json 的 signer_startup。

## 调度与密码恢复

- 混合正常任务、损坏的 JSON 和非对象配置，检查正常任务注册、按账号隔离的失败数和列表可用性。原地修复配置后，应只重试失败任务，恢复就绪。
- 拒绝向历史表插入，检查原执行标记保留、任务状态与再次手动启动的错误码、就绪状态及调度面板。恢复写入后应仅保存一次原始结果，沿用完成时间，不再执行签到。关闭时不应遗留后台重试。
- 129 字符的新密码不应通过初始化或改密，拒绝后原密码仍有效。已有超长密码应能完整登录，再改为 128 字符并重新登录。
- 浏览器在调度失败时停留于账号任务页，确认故障提示和任务信息随恢复自动刷新，成功后不再轮询，切换账号时不接受旧请求结果。

运行下方 runtime_upgrade.py，检查 runtime-upgrade.json 中的 recovery_checks。
浏览器复验沿用 resource_convergence.md 的服务命令，另加 `--recover-task`。登录后打开
`/dashboard/account-tasks?name=acct00`，首次读取调度状态时服务修复预置的坏配置。
记录调度失败提示，等待它消失并出现 Recovered task，检查恢复后不再请求调度状态。

先覆盖以下失败场景。验收只使用临时 SQLite、一次性 PostgreSQL 和模拟账号。

- 新旧 Python 的锁文件解析不同，构建缺少运行依赖、CLI 入口或平台加速库。
- 应用导入修改全局 SQLite 或第三方客户端行为，文件会话丢失锁等待时间。
- 配置忽略 APP_ 环境变量、DATABASE_URL 回退或旧版任务，错误接受布尔数字、非法动作，丢失导出字段。
- 旧 bcrypt 用户无法登录，错误密码或未通过 TOTP 时提前迁移，密码更新被并发迁移覆盖。
- v2 数据库升级时布尔默认值不兼容或已有历史丢失。重复启动重复写入中断记录。
- 启动时个别调度注册失败却报告就绪，重试重复注册、丢失计划或关闭后仍继续。
- 账号等待期间重复启动、服务关闭时任务泄漏、异常重启后重复发送已执行的动作。
- 数据库等待阻塞事件循环，调度变更与提交失去一致性。继续执行已有 panel_scale、
  resource_efficiency、resource_convergence 和 PostgreSQL 验收。

运行 `python tests/e2e/runtime_upgrade.py --output /tmp/resource-e2e`，检查
`runtime-upgrade.json`。脚本不连接 Telegram。数据库内的模拟中断代表进程在写入历史前退出。

## 前端与事件引擎升级

- React 19 下登录态恢复、切换账号、关闭弹窗或异步加载时可能重复发请求、覆盖新状态。用 resource_convergence.md 的浏览器流程复验，并检查新增和编辑任务的动作表单。
- 前端 API 类型可能漏掉后端字段、错误声明可空性或把未知动作当成有效动作。运行生成脚本的 --check 模式与严格类型检查，再用 HTTP 创建、读取、更新动作序列。
- 动作顺序、等待边界、成功判定和重试状态可能在拆分时改变。对同一份 API 数据进行执行引擎配置转换，使用模拟消息完成一轮签到，并保留 JSON 结果。
- 数据迁移可能覆盖旧日志、误降级、漏建索引、重复写版本或在失败后留下部分更新。在 SQLite 和 PostgreSQL 上从历史结构反复升级，拒绝未来版本并验证故障后可重试。沿用 schema_version 表，现有 v6 不应发生业务数据重写。

在已激活 Python 虚拟环境的终端中进入 `frontend`，运行 `npm run api:check`、
`npm run typecheck` 和 `npm run build`。按照 [浏览器验收](resource_convergence.md)
启动隔离服务，执行完 `verifyTaskIsolation`、`verifyChatPicker` 和
`verifyChatPickerRaces` 后，重新打开 `/dashboard/account-tasks?name=acct00&new=1`，
调用同一模块中的 `verifyActionEditor(page, '/tmp/convergence')`。检查
`action-editor.json`，确认等待 301 秒被拦截，创建时 1 秒、修改后 2 秒，
刷新后保留发送文本和等待时长。重复整套验收前重启隔离服务。

## UTC 时间与两步验证

- 进程退出时临时目录和数据库连接可能残留。检查完整进程日志，包含测试结果之后的退出阶段。
- 在非 UTC 时区运行时，数据库默认时间、缓存过期判断和历史清理可能偏移，或出现带时区与无时区时间相减的错误。检查数据库中的时间仍为无时区 UTC。
- 账号检测和二维码初始、轮询时间可能丢失 `Z`、重复附加偏移量或与实际过期秒数不符。检查 HTTP 返回值并与会话中的 Unix 时间对照。
- 测试账号密钥过短会触发安全警告。验证新密钥长度，确认密码迁移、重启不会改变已绑定的 TOTP 密钥，且未提供验证码时仍拒绝登录。

在仓库根目录激活对应的 Python 环境后运行以下命令。验收记录只保存校验结果，不保存验证码或密钥。

```sh
export TZ=Asia/Shanghai
python -W error -m pytest -q -W error
python -W error tests/e2e/runtime_upgrade.py --output /tmp/tg-utc
python -W error tests/e2e/resource_efficiency.py --output /tmp/tg-utc
python -W error tests/e2e/resource_convergence.py --output /tmp/tg-utc
```
