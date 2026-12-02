# 检索配置与算法

此目录提供检索配置模板、模型存放路径和检索脚本，供 PostgreSQL 向量 worker 使用。安装及配置步骤见[仓库说明](../README.md)。

- `config/retrieval.example.json`：配置模板，首次部署时复制为 `config/retrieval.json`。
- `models/`：本地模型权重，需单独准备，不提交到 Git。
- `scripts/`：文献检索、条件对照和规则检查。

默认 embedding 为 `intfloat/multilingual-e5-small`，reranker 为 `BAAI/bge-reranker-base`。恢复已有向量库时，使用与入库时一致的模型和文本前缀。

条件对照按底物、产物、产率类型及已知条件匹配。缺失条件会列入 `unknown_conditions`，这样的结果应作为候选对照阅读，不能据此认定为严格单变量实验。

平台数据库操作使用仓库根目录说明中的统一入口；`scripts/` 中还保留了早期本地检索库的命令，不作为平台数据库的维护入口。
