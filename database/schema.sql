BEGIN;
CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS rag_demo AUTHORIZATION photochem;
CREATE SCHEMA IF NOT EXISTS rag_search AUTHORIZATION photochem;
SET LOCAL ROLE photochem;
CREATE TABLE IF NOT EXISTS rag_demo.documents(document_id text PRIMARY KEY,version text NOT NULL,title text NOT NULL,doi text,markdown text NOT NULL,manifest jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS rag_demo.chunks(chunk_id text PRIMARY KEY,document_id text NOT NULL REFERENCES rag_demo.documents ON DELETE CASCADE,data jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS rag_demo.reactions(reaction_id text PRIMARY KEY,document_id text NOT NULL REFERENCES rag_demo.documents ON DELETE CASCADE,data jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS rag_demo.reaction_chunks(reaction_id text REFERENCES rag_demo.reactions ON DELETE CASCADE,chunk_id text REFERENCES rag_demo.chunks ON DELETE CASCADE,PRIMARY KEY(reaction_id,chunk_id));
CREATE TABLE IF NOT EXISTS rag_demo.packages(document_id text PRIMARY KEY REFERENCES rag_demo.documents ON DELETE CASCADE,version text NOT NULL,archive bytea NOT NULL,published_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS rag_demo.vector_jobs(document_id text PRIMARY KEY REFERENCES rag_demo.documents ON DELETE CASCADE,paper text NOT NULL UNIQUE,version text NOT NULL,status text NOT NULL CHECK(status IN ('queued','running','ready','failed')),vector_count integer NOT NULL DEFAULT 0,error text,updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS rag_search.documents(paper text PRIMARY KEY,collection text NOT NULL,fingerprint text NOT NULL,metadata jsonb NOT NULL,embedding_spec jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS rag_search.evidence(paper text NOT NULL REFERENCES rag_search.documents(paper) ON DELETE CASCADE,id text NOT NULL,payload jsonb NOT NULL,embedding vector(384) NOT NULL,PRIMARY KEY(paper,id));
CREATE TABLE IF NOT EXISTS rag_demo.catalog_v2_meta(document_id text PRIMARY KEY REFERENCES rag_demo.documents ON DELETE CASCADE,category text NOT NULL,subcategory text NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS rag_demo.catalog_v2_deleted(document_id text PRIMARY KEY,title text,doi text,version text,deleted_at timestamptz NOT NULL DEFAULT now());
CREATE OR REPLACE FUNCTION rag_demo.prevent_deleted_republish() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 PERFORM pg_advisory_xact_lock(hashtext(NEW.document_id));
 IF EXISTS(SELECT 1 FROM rag_demo.catalog_v2_deleted WHERE document_id=NEW.document_id) THEN
  RAISE EXCEPTION '该文献的入库副本已被人工删除，禁止自动重新发布';
 END IF;
 RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS v2_no_resurrection ON rag_demo.documents;
CREATE TRIGGER v2_no_resurrection BEFORE INSERT OR UPDATE ON rag_demo.documents FOR EACH ROW EXECUTE FUNCTION rag_demo.prevent_deleted_republish();
COMMIT;
