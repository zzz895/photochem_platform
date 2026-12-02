# 光化学文献提取、标注与入库平台

用于从光化学文献中提取反应记录，经人工核对后入库，并提供文献与反应检索。

流程：上传 PDF → AI 提取与整理 → 人工核对结构、条件和数值 → 管理员审核发布 → 数据库与向量索引。

## 目录

- `annotation_platform_v2/`：标注、注册、审阅、结构编辑、发布。
- `uniparser_annotation_pilot_v1/`：PDF 提取、模型整理、任务投递及新版数据库页面。
- `dsh_postgres_v1/`：PostgreSQL 入库和向量 worker，包含必要 baseline 算法。
- `dsh_retrieval_pilot_v1/`：检索算法及配置模板。
- `database/schema.sql`：新版文献、反应、向量任务和删除保护表。用户/标注表由 Flask 初始化。


## 环境与安装

运行环境：Linux、Python 3.12、PostgreSQL 和 pgvector。两个平台共用仓库根目录的 `requirements.txt`。

### 创建环境与安装依赖

在仓库根目录（包含 requirements.txt）执行：

```bash
conda create -n photochem-platform python=3.12 pip -y
conda activate photochem-platform
python -m pip install -r requirements.txt
python -m pip check
python -c "import sys; print(sys.executable); print(sys.version)"
```

## 新部署数据库（仅首次）

先由数据库管理员创建 LOGIN 角色 `photochem`（交互设置密码）和独立数据库 `photochem_annotation_v2`，所有者为 `photochem`。pgvector 须已安装。

以数据库管理员连接新库执行 schema.sql，例如：

```bash
psql -X -v ON_ERROR_STOP=1 -h 127.0.0.1 -p 55432 -U postgres -d photochem_annotation_v2 -f database/schema.sql
python annotation_platform_v2/configure_v2.py
python annotation_platform_v2/run_v2.py init
```

configure_v2 交互输入数据库 URL 和管理员密码，生成权限 0600 的 config.private.json。URL 指向 photochem_annotation_v2；禁止旧库和查询参数。`init` 仅用于首次建表；已有实例重启不需要重新初始化。

## 启动与重启

### 密钥与登录密码

仓库不附带 API 密钥、数据库密码或管理员账户。部署者需要自行准备以下配置；密钥只在服务器终端输入，不上传到 GitHub。

| 配置 | 用途与设置方式 |
| --- | --- |
| `UNIPARSER_API_KEY` | PDF 提取服务的 API 密钥，启动自动提取页面时输入。 |
| `LLM_API_KEY` | 模型服务的 API 密钥，启动自动提取页面时输入，须与 `LLM_BASE_URL`、`LLM_MODEL` 对应。 |
| `WORKFLOW_UI_PASSWORD` | 自动提取页面的访问密码，启动时自行设置，与标注平台密码分开。 |
| 标注平台管理员密码 | 新数据库首次运行 `configure_v2.py` 时设置（至少 8 位），再运行 `run_v2.py init` 创建管理员，默认姓名为“管理员”。 |
| `PLATFORM_ADMIN_PASSWORD` | 自动提取页面向标注平台投递任务时使用；启动时填写上面同一个管理员密码。 |

当前网页启动脚本每次都会提示输入网页密码、两个 API 密钥和标注平台管理员密码，输入时不会显示字符。无需另外上传名为 `uniparser_key` 或 `llm_key` 的文件。

如果连接的是原有数据库，管理员账户和密码沿用数据库中的记录，不需要重新注册或设置密码；更换 Conda 环境不会改变账户。`config.private.json` 需要在服务器上私下保留或重新配置。已有管理员的密码不会因为修改配置中的 `ADMIN_PASSWORD` 或再次运行 `init` 而被重置；投递任务时应输入该账户实际使用的密码。

先确认 PostgreSQL 已运行。三个终端都先执行 `source /安装路径/conda.sh`，再进入仓库根目录，分别执行：

```bash
conda activate photochem-platform
# 标注平台，默认 8002
python annotation_platform_v2/run_v2.py serve --port 8002
```

```bash
conda activate photochem-platform
# 自动提取页面，默认 8010；交互输入网页密码及 API 密钥
python uniparser_annotation_pilot_v1/start_catalog_v2.py check
python uniparser_annotation_pilot_v1/start_catalog_v2.py web
```

```bash
conda activate photochem-platform
# 完成下述检索配置后启动，一个实例只运行一个 worker
python uniparser_annotation_pilot_v1/start_catalog_v2.py worker
```

入口统一从 annotation_platform_v2/config.private.json 读取数据库连接。不要直接使用旧库的 pg_library.py 命令。API 密钥在启动时交互输入，由进程环境读取。

## 提取模型配置

默认模型为 `deepseek-v4.1-flash`，可通过 `LLM_MODEL` 修改。模型 ID 应与 API 服务商提供的名称一致。

网页入口及 workflow.py 支持通过环境变量配置，命令行 `--model`（支持该参数的入口）优先于环境变量：

```bash
export LLM_MODEL='deepseek-v4.1-flash'
# 更换 API 服务时，设置与模型 ID 配套的 OpenAI 兼容接口地址：
# export LLM_BASE_URL='https://your-provider.example/v1'
```

`organize.py` 中设有默认接口地址。使用其他服务商时，设置 `LLM_BASE_URL`、`LLM_MODEL` 和对应密钥。

## 检索配置与运行资源

首次部署时，复制检索配置模板：

```bash
cp dsh_retrieval_pilot_v1/config/retrieval.example.json dsh_retrieval_pilot_v1/config/retrieval.json
```

已有配置时不要覆盖。模板沿用原实例配置：

- embedding：`intfloat/multilingual-e5-small`，模型目录 `models/intfloat__multilingual-e5-small`；query/passage 前缀分别为 `query: `、`passage: `。
- reranker：`BAAI/bge-reranker-base`，模型目录 `models/BAAI__bge-reranker-base`。

权重由部署者在检索组件对应路径另行准备，不进 Git。当前 SQL 为 384 维，检索既有向量必须使用一致的 embedding 模型与前缀；原配置未记录权重 revision，恢复时优先复用原实例权重。Ketcher 结构编辑器的静态资源及第三方许可证随源码提供。

实际数据库、上传 PDF、任务缓存和账户不随仓库提供。恢复现有业务数据应另做私有数据库备份，不能上传 Git。

## 权限

学生注册后可作为标注员（annotator）登录，无需管理员批准注册。标注结果由管理员审核并发布。自动提取页面使用独立的访问密码，启动时设置。公网部署需要配置 HTTPS 和反向代理。

