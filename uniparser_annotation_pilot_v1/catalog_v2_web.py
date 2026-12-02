def install(ns):
    from flask import request, jsonify
    import catalog_v2 as db

    app = ns["app"]
    # Existing stage6 imports database_catalog; use the same new database checker.
    import database_catalog

    database_catalog.platform_search_ready = db.platform_search_ready

    def listing():
        try:
            return jsonify(db.catalog())
        except Exception:
            app.logger.exception("V2 catalog unavailable")
            return jsonify(error="新版数据库未就绪，请检查初始化及连接配置"), 503

    app.view_functions["database"] = listing

    def operation(fn, *args):
        try:
            return jsonify(fn(*args))
        except ValueError as e:
            return jsonify(error=str(e)), 409
        except Exception:
            app.logger.exception("V2 catalog operation failed")
            return jsonify(error="数据库操作失败，事务已回滚；请查看服务端日志"), 503

    @app.post("/api/database/preview-delete")
    def v2_preview():
        return operation(db.preview, (request.get_json() or {}).get("ids"))

    @app.post("/api/database/delete")
    def v2_delete():
        data = request.get_json() or {}
        return operation(db.delete, data.get("ids"), data.get("confirmation"))

    @app.post("/api/database/classify")
    def v2_classify():
        data = request.get_json() or {}

        def change():
            db.classify(
                data.get("id"), data.get("category"), data.get("subcategory", "")
            )
            return dict(ok=True)

        return operation(change)

    # Presentation-only overlay: never write running into ui.json; that file
    # belongs to the workflow scheduler, not to the embedding worker.
    original_jobs = app.view_functions["jobs"]

    def jobs_with_vector_state():
        response = app.make_response(original_jobs())
        if response.status_code != 200:
            return response
        data = response.get_json()
        if not isinstance(data, dict):
            return response
        items = data.get("jobs", [])
        ids = list(
            {
                str(j.get("platform", {}).get("document_id"))
                for j in items
                if j.get("platform", {}).get("document_id")
            }
        )
        data["vector_state_error"] = None
        try:
            states = {}
            if ids:
                with db.connect() as c:
                    c.execute("SET TRANSACTION READ ONLY")
                    rows = c.execute(
                        "SELECT document_id,version,status,vector_count,error FROM rag_demo.vector_jobs WHERE document_id = ANY(%s)",
                        (ids,),
                    ).fetchall()
                    states = {
                        str(did): dict(version=v, status=s, vectors=n, error=e)
                        for did, v, s, n, e in rows
                    }
            for j in items:
                did = str(j.get("platform", {}).get("document_id", ""))
                if did in states:
                    j["vector_job"] = states[did]
        except Exception:
            app.logger.exception("Vector display status unavailable")
            data["vector_state_error"] = (
                "向量状态暂时无法读取，请查看网页服务日志；未停止后台计算。"
            )
        return jsonify(data)

    app.view_functions["jobs"] = jobs_with_vector_state
