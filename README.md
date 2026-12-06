# 签名网关

接收签名请求并按证书类型分配签名通道，核验签名结果、记录操作审计和证书轮换。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/routers/reverification.py  补验签章定位与补验编排接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/reverification.py  R20/R21 补验定位、资格、凭据和来源快照
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 证书管理 | `certificate` | 证书 | 证书编号、证书类型、颁发机构 |
| 签名通道 | `channel` | 通道 | 通道编号、通道类型、当前负载 |
| 签名请求 | `request` | 签名请求 | 请求编号、请求摘要、请求时间 |
| 签名结果 | `result` | 签名结果 | 结果编号、签名值、签名时间 |
| 轮换策略 | `rotate` | 轮换 | 轮换编号、旧证书号、新证书号 |
| 审计记录 | `audit` | 审计 | 审计编号、操作时间、操作类型 |
| 证书吊销 | `revoke` | 吊销 | 吊销编号、证书编号、吊销原因 |
| 签名策略 | `policy` | 策略 | 策略名称、算法类型、密钥长度 |
| 频率限制 | `throttle` | 频率 | 限制编号、请求上限、时间窗口 |
| 时间戳服务 | `timestamp` | 时间戳 | 时间戳编号、签章时间、时间戳令牌 |
| 批量签名 | `batch_sign` | 批量签名 | 批次编号、待签数量、完成数量 |
| 证书链 | `chain` | 证书链 | 链编号、根证书号、中间证书 |
| 在线验证 | `ocsp` | 在线验证 | 验证编号、证书编号、验证时间 |
| 加密机状态 | `hsm` | 加密机 | 设备编号、运行状态、密钥槽数 |
| 密钥备份 | `backup` | 密钥备份 | 备份编号、备份日期、备份方式 |
| 租户隔离 | `tenant` | 租户 | 租户编号、租户名称、签章额度 |
| 异常告警 | `alert` | 告警 | 告警编号、告警类型、告警时间 |
| 批量签章 | `batch` | 批量签章 | 批次编号、任务数量、完成条数 |
| 链上存证 | `notarize` | 存证 | 存证编号、交易哈希、存证时间 |
| 额度管理 | `limit` | 额度 | 额度编号、日剩余量、月剩余量 |

## 补验签章定位（R20/R21 验收场景）

在通用签名结果之外，新增独立的补验领域服务 `app/services/reverification.py` 与路由 `app/routers/reverification.py`，前端入口为侧边栏“补验定位”（`/reverification`）。

核心检索接口：

```http
GET /api/reverification/locations
    ?certificate_no=CERT-REV-SAME
    &start_time=2026-12-01T10:00:00+08:00
    &end_time=2026-12-01T10:00:59+08:00
    &verify_conclusion=验签通过
    &result_no=R20
    &time_field=any
```

兼容路径：`GET /api/signature-locations`、`GET /api/result/locate`，也支持 `POST /api/reverification/locations/search`。检索会合并专用补验定位表和既有 `result` 模块中的签名结果投影；从通用签名结果发起受理时，会先物化为专用定位记录。时间字段支持 `any`（当前/更正后/更正前保留时间任一命中）、`current`（更正后）和 `original`（更正前原时间）。同一证书同一分钟的 R20、R21 不会按证书或时间去重，各自返回独立结果编号和查找凭证。

编排接口包括：

- `POST /api/reverification/scenario/seed`：载入 R20/R21、R22 未确认来源、R30 独立轮次及两项 R20 独立资格。
- `POST /api/reverification/cases`：提交补验受理；可不传 `evidence_id`，表示补验员未指定时间凭据。
- `POST /api/reverification/evidence`：登记先前时间戳、更正证明、迟到证明或新补送凭据。
- `POST /api/reverification/qualifications` / `.../{id}/approve`：登记并批准“旧时间复核”和“更正后取证”两项独立资格。
- `POST /api/reverification/cases/{id}/select-evidence`：显式锁定唯一采用来源；旧凭据采用原时间，更正后凭据采用更正时间。
- `POST /api/timestamp/reverification-continue`：时间戳服务凭 `lookup_credential`（如 `BV-LOOKUP-R20`）续办。
- `GET /api/reverification/review-queue`：待复核清单。
- `POST /api/reverification/cases/{id}/review`：复核通过后案件生效并冻结来源快照。
- `POST /api/reverification/cases/{id}/interrupt` / `/recover`：模拟迟到证明导致中断及恢复；定位数据持久化，恢复后仍可按结果编号和原时间区间检索。
- `POST /api/reverification/cases/{id}/new-round`：原补验生效后登记另一轮证明；原案件的 `adoption` 与 `source_snapshot` 不被改写。
- `POST /api/reverification/cases/{id}/actions`：兼容工作台统一动作契约（`{"action":"时间戳续办","values":{...}}`），支持中文动作名；场景初始化还提供 `/api/reverification/setup`、`/scenario/load` 等别名。

关键不变量由 `backend/tests/test_reverification.py` 覆盖：未选定已确认来源时续办返回 `ok:false` 且状态为“时间戳补验待核”；未确认来源不能与迟到文件拼成已补验；详情只关联一个实际采用的时间/凭据；R20/R21 始终保留两条；独立轮次可检索且已生效结果保留当时来源。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
