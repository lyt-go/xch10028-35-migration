# 考古发掘资料管理系统

考古学家、发掘技师和文物修复师共同管理考古发掘探方，记录出土遗物遗存，鉴定修复后按发掘规程编制报告归档。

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
│   ├── app/services/<key>.py    每个模块独立领域逻辑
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
| 遗址登记 | `site_register` | 遗址档案 | 遗址编号、遗址名称、所属年代 |
| 探方布设 | `trench_layout` | 探方档案 | 探方编号、所属遗址、边长尺寸 |
| 地层记录 | `stratum_record` | 地层档案 | 所属探方、层位编号、土层描述 |
| 遗物登记 | `artifact_register` | 遗物档案 | 遗物编号、出土地点、出土层位 |
| 遗迹记录 | `feature_record` | 遗迹档案 | 遗迹编号、所属探方、遗迹类型 |
| 摄影记录 | `photography_log` | 照片档案 | 拍摄对象、拍摄类型、拍摄角度 |
| 绘图档案 | `drawing_archive` | 绘图记录 | 绘图编号、绘图对象、绘图类型 |
| 土样采集 | `soil_sample_tag` | 土样档案 | 样品编号、取样探方、取样层位 |
| 测年鉴定 | `dating_test` | 测年记录 | 送检样品、测年方法、测年结果 |
| 文物修复 | `restoration_record` | 修复档案 | 修复对象、病害类型、修复方法 |
| 保存环境 | `conservation_env` | 环境记录 | 保存空间、温度读数、湿度读数 |
| 陶器类型学 | `ceramic_typology` | 类型记录 | 器物编号、器型类型、纹饰描述 |
| 发掘日志 | `daily_journal` | 日志档案 | 发掘日期、所属探方、工作内容 |
| 测绘记录 | `survey_mapping` | 测绘数据 | 测绘对象、测绘方法、控制点数量 |
| 田野报告 | `field_report` | 报告档案 | 报告编号、所属遗址、报告章节 |
| 学术论文 | `academic_paper` | 论文档案 | 论文标题、研究遗址、作者团队 |
| 合作团队 | `cooperation_team` | 团队档案 | 团队名称、所属机构、参与人员 |
| 公众传播 | `public_outreach` | 传播资料 | 资料名称、传播主题、目标受众 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 保存环境读数存量换版

`conservation_env` 的温湿度/光照读数由含单位字符串（如 `68°F`）迁移为
「可读的源单位 + 标准读数」结构（温度统一到 °C）。存量按版本管理，
迁移凭据、修复验收与值班校正持久化在 `app/readings_store.py` 的独立表中：

- `POST /api/conservation-env/migration/start` 启动/继续换版（分批，`batch_size` 可调）
- `POST /api/conservation-env/migration/pause` 暂停；`POST .../migration/rollback` 回切上一版
- `GET  /api/conservation-env/migration/state` 版本与进度
- `GET  /api/conservation-env/compat-readings` 当前版本兼容读数视图（仅转换成功记录）
- `GET  /api/conservation-env/pending-review` 无单位值/解析失败的待核读数及办理原因（回切前后可查）
- `GET  /api/conservation-env/vouchers/{id}`、`GET .../vouchers?record_id=` 迁移凭据复核
- `POST /api/conservation-env/acceptances` 办理修复验收（采用值快照随验收保存）
- `GET  /api/conservation-env/acceptances/{id}` 已签验收实际值与凭据链
- `POST /api/conservation-env/corrections` 值班记录补报校正（按测点+监测时段幂等）
- `POST /api/conservation-env/corrections/{id}/adopt` 采纳校正（之后的验收用新值，已签验收不变）

规则：未决校正不影响验收；转换失败的读数留在待核，进不了兼容查询，
也不能作为验收证据；暂停/回切后复投原校正不会重复增加监测时段。
场景验证：`cd backend && .venv/bin/python scripts/verify_env_migration.py`
（使用独立临时库，覆盖 68°F→20°C 签署、69.8°F→21°C 校正、回切复投等 43 项检查）。
