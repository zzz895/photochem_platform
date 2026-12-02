# PostgreSQL 入库与检索

负责反应记录、文献证据和向量索引的读写。`platform_worker.py` 处理向量任务，`pg_library.py` 提供检索，`baseline/` 保存共用检索算法。

安装与数据库配置见[仓库说明](../README.md)。平台使用 `annotation_platform_v2/config.private.json` 中的连接，通过统一入口启动：

```bash
conda activate photochem-platform
python uniparser_annotation_pilot_v1/start_catalog_v2.py worker
```

以上命令在仓库根目录执行，同一实例运行一个 worker。检索模型和配置位于相邻的 `dsh_retrieval_pilot_v1/`，部署时保留两个目录的相对位置。

`plugin.mjs` 和 `model_view.mjs` 用于 DSH 检索结果展示；两个网页平台的启动不需要运行 DSH。
