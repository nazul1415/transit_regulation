"""El adaptador de embeddings habla el protocolo /v1/embeddings (TEI, vLLM, OpenAI)."""

import httpx
import pytest

from app.infrastructure.embeddings.openai_compatible import EmbeddingError, OpenAICompatibleEmbeddings


def _cliente(dim: int) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        import json

        cuerpo = json.loads(request.content)
        assert cuerpo["model"] == "BAAI/bge-m3"
        data = [{"index": i, "embedding": [0.1] * dim} for i, _ in enumerate(cuerpo["input"])]
        return httpx.Response(200, json={"data": list(reversed(data))})

    return httpx.Client(base_url="http://emb/v1", transport=httpx.MockTransport(handler))


def test_embeddings_por_lotes():
    emb = OpenAICompatibleEmbeddings("http://emb/v1", "BAAI/bge-m3", 4, batch_size=2, client=_cliente(4))
    assert len(emb.embed_documents(["a", "b", "c"])) == 3
    assert len(emb.embed_query("hola")) == 4


def test_dimension_incorrecta():
    emb = OpenAICompatibleEmbeddings("http://emb/v1", "BAAI/bge-m3", 1024, client=_cliente(4))
    with pytest.raises(EmbeddingError):
        emb.embed_query("hola")


def test_envia_dimensions_y_reintenta_ante_429(monkeypatch):
    import json

    monkeypatch.setattr("time.sleep", lambda _s: None)
    llamadas = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        llamadas["n"] += 1
        cuerpo = json.loads(request.content)
        assert cuerpo["dimensions"] == 4
        if llamadas["n"] == 1:
            return httpx.Response(429)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1] * 4}]})

    cliente = httpx.Client(base_url="http://emb/v1", transport=httpx.MockTransport(handler))
    emb = OpenAICompatibleEmbeddings("http://emb/v1", "m", 4, send_dimensions=True, client=cliente)
    assert len(emb.embed_query("hola")) == 4
    assert llamadas["n"] == 2


def test_error_no_reintentable_falla_de_inmediato():
    cliente = httpx.Client(
        base_url="http://emb/v1", transport=httpx.MockTransport(lambda r: httpx.Response(401))
    )
    emb = OpenAICompatibleEmbeddings("http://emb/v1", "m", 4, client=cliente)
    with pytest.raises(EmbeddingError):
        emb.embed_query("hola")


def test_respuesta_sin_index_conserva_el_orden():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"embedding": [1.0] * 4}, {"embedding": [2.0] * 4}]})

    cliente = httpx.Client(base_url="http://emb/v1", transport=httpx.MockTransport(handler))
    emb = OpenAICompatibleEmbeddings("http://emb/v1", "m", 4, client=cliente)
    assert emb.embed_documents(["a", "b"]) == [[1.0] * 4, [2.0] * 4]


def test_consulta_de_usuario_falla_rapido_ante_429(monkeypatch):
    esperas: list[float] = []
    monkeypatch.setattr("time.sleep", esperas.append)
    cliente = httpx.Client(
        base_url="http://emb/v1", transport=httpx.MockTransport(lambda r: httpx.Response(429))
    )
    emb = OpenAICompatibleEmbeddings("http://emb/v1", "m", 4, max_retries=40, client=cliente)
    with pytest.raises(EmbeddingError):
        emb.embed_query("hola")
    assert len(esperas) == 2 and max(esperas) <= 3.0
