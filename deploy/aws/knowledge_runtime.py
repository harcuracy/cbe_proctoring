"""Optional knowledge settings injected only into the backend container."""

KNOWLEDGE_DEFAULTS = {
    'COURSE_KNOWLEDGE_ENABLED': 'false',
    'COURSE_PDF_UPLOAD_ENABLED': 'false',
    'COURSE_TEXT_INGESTION_ENABLED': 'false',
    'QDRANT_URL': '',
    'QDRANT_API_KEY': '',
    'QDRANT_COLLECTION': '',
    'QDRANT_VECTOR_NAME': '',
    'RAG_EMBEDDING_MODEL': '',
    'RAG_EMBEDDING_DIMENSIONS': '1536',
    'RAG_EMBEDDING_BASE_URL': 'https://api.openai.com/v1',
    'RAG_EMBEDDING_API_KEY': '',
    'RAG_EMBEDDING_SEND_DIMENSIONS': 'true',
    'QDRANT_QUESTION_COLLECTION': '',
    'EXAM_QUESTION_REUSE_POLICY': 'learner',
}

# Defaults preserve deployments originally provisioned with OpenAI. Explicit
# provider updates can select Gemini without rebuilding provider-specific code.
PROVIDER_DEFAULTS = {
    'VLM_PROVIDER': 'openai',
    'VLM_MODEL': 'gpt-5.4-mini',
    'VLM_API_KEY': '',
    'GEMINI_API_KEY': '',
    'EXAM_GENERATION_MODEL': '',
}

RUNTIME_DEFAULTS = {**KNOWLEDGE_DEFAULTS, **PROVIDER_DEFAULTS}
