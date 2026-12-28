# ITSP 与电商子公司统一系统

主站和商城使用同一 Web 入口、实名人员目录和 PostgreSQL 业务库。主站位于 `/`，商城位于 `/shop/`。人员管理员可以给同一账号开通一个或两个模块，显式绑定原商城员工。两边继续分别记账。

**现行业务和数据共享是基线。** 参考价、销量、库存、图库、机型适配、PN 变更、维修投递及回执都按原方向与原条件共享。首次使用须按旧环境逐项核对开关、同步任务和人员。详见 [D-0085](docs/decisions/0065-统一入口与子公司边界.md)。

## 本机开发

准备 Bash、Python 3、OpenSSL 和 Docker Compose。先阅读[运行要求](ops/unified/compose.md)。以下命令从仓库根目录运行，只用于全新的开发环境。将示例账号和姓名替换为首位管理员信息。

```bash
bash ops/unified/stack.sh up
bash ops/unified/stack.sh admin chen "陈经理"
bash ops/unified/stack.sh smoke
```

打开[本机入口](http://127.0.0.1:8080/)。首次管理员设密后，在账号管理中分配商城资格。按需启用[共享任务](ops/unified/shared.md)和[原生协作表](ops/unified/collab.md)。协作表编辑仍需原生身份。停止开发服务使用 `bash ops/unified/stack.sh down`。

## 工程与验收

- [工程时间线](docs/unified/README.md)和[领域约定](CONTEXT.md)记录设计、反例与验证范围。
- [数据库](ops/unified/database.md)、[旧库导入演练](ops/unified/migration.md)、[首次接管](ops/unified/cutover.md)、[备份恢复](ops/unified/backup.md)和[外部原件核对](ops/unified/assets.md)分别说明数据处理边界。
- [持续集成](ops/unified/ci.md)及[业务联测](ops/unified/business-smoke.md)说明验证方式。联测会写入合成业务记录，只能使用一次性演练栈。

本仓为独立集成候选。开发栈中的空库、合成样本与默认开关不能直接用于现网切换。
