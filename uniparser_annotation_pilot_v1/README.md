# 文献自动提取平台

上传 PDF 后调用解析与模型接口整理反应记录，生成标注任务，并投递到标注平台。提取结果需要人工核对后发布。

环境安装、数据库配置和启动命令见[仓库说明](../README.md)。从仓库根目录启动：

```bash
conda activate photochem-platform
python uniparser_annotation_pilot_v1/start_catalog_v2.py check
python uniparser_annotation_pilot_v1/start_catalog_v2.py web
```

主要入口：

- `start_catalog_v2.py`：读取共享数据库配置，启动网页、向量 worker 或检索。
- `web_pipeline.py`：网页任务管理。
- `workflow.py`、`organize.py`、`organize_tasks.py`：解析与模型整理。
- `export_platform.py`、`send_platform.py`：生成并投递标注任务。
- `catalog_v2.py`、`catalog_v2_web.py`：数据库连接与管理页面。

模型通过 `LLM_MODEL` 配置，默认 `deepseek-v4.1-flash`；接口地址使用 `LLM_BASE_URL`。密钥在启动时输入。

格式校验只检查任务能否导入。结构、实验条件、产率类型和立体选择性数值仍需对照原文确认。
