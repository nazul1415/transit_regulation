"""Embeddings por API compatible con OpenAI (/v1/embeddings).

Funciona con Hugging Face TEI, vLLM, Infinity u OpenAI. El modelo (p. ej. bge-m3)
corre en el servidor de inferencia; este backend no carga PyTorch.
"""

from __future__ import annotations

import time
from collections.abc import Sequence

import httpx

_REINTENTABLES = {429, 500, 502, 503, 504}


class EmbeddingError(RuntimeError):
    pass


def _espera(resp: httpx.Response | None, intento: int, tope: float) -> float:
    """Segundos a esperar: Retry-After si el proveedor lo manda; si no, espera creciente."""
    try:
        return min(float(resp.headers["Retry-After"]), tope)  # type: ignore[union-attr]
    except (AttributeError, KeyError, ValueError):
        return min(1.0 * 2.0**intento, tope)


class OpenAICompatibleEmbeddings:
    def __init__(
        self,
        base_url: str,
        model: str,
        dimension: int,
        api_key: str | None = None,
        batch_size: int = 32,
        timeout_s: float = 60.0,
        query_prefix: str = "",
        document_prefix: str = "",
        send_dimensions: bool = False,
        max_retries: int = 5,
        client: httpx.Client | None = None,
    ) -> None:
        self._model = model
        self._dimension = dimension
        self._batch_size = batch_size
        self._query_prefix = query_prefix
        self._document_prefix = document_prefix
        self._send_dimensions = send_dimensions
        self._max_retries = max_retries
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = client or httpx.Client(
            base_url=base_url.rstrip("/"), headers=headers, timeout=timeout_s
        )

    @property
    def dimension(self) -> int:
        return self._dimension

    @property
    def model_name(self) -> str:
        return self._model

    def _embed(
        self, texts: Sequence[str], max_retries: int | None = None, espera_max: float = 65.0
    ) -> list[list[float]]:
        vectores: list[list[float]] = []
        for i in range(0, len(texts), self._batch_size):
            lote = list(texts[i : i + self._batch_size])
            payload: dict = {"model": self._model, "input": lote}
            if self._send_dimensions:
                payload["dimensions"] = self._dimension
            resp = self._post_con_reintentos(
                payload, self._max_retries if max_retries is None else max_retries, espera_max
            )
            datos = resp.json()["data"]
            if all("index" in d for d in datos):  # Gemini no siempre lo manda: entonces vale el orden
                datos = sorted(datos, key=lambda d: d["index"])
            if len(datos) != len(lote):
                raise EmbeddingError(f"Se pidieron {len(lote)} embeddings y llegaron {len(datos)}")
            for d in datos:
                if len(d["embedding"]) != self._dimension:
                    raise EmbeddingError(
                        f"El modelo devolvió dimensión {len(d['embedding'])}, se esperaba {self._dimension}"
                    )
                vectores.append(d["embedding"])
        return vectores

    def _post_con_reintentos(self, payload: dict, max_retries: int, espera_max: float) -> httpx.Response:
        """Reintenta con espera creciente ante 429/5xx (cuotas de proveedores por API)."""
        for intento in range(max_retries + 1):
            try:
                resp = self._client.post("/embeddings", json=payload)
                if resp.status_code in _REINTENTABLES and intento < max_retries:
                    time.sleep(_espera(resp, intento, espera_max))
                    continue
                resp.raise_for_status()
                return resp
            except httpx.HTTPStatusError as exc:
                raise EmbeddingError(f"Error al pedir embeddings: {exc}") from exc
            except httpx.HTTPError as exc:
                if intento < max_retries:
                    time.sleep(_espera(None, intento, espera_max))
                    continue
                raise EmbeddingError(f"Error al pedir embeddings: {exc}") from exc
        raise EmbeddingError("Error al pedir embeddings: reintentos agotados")  # pragma: no cover

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return self._embed([self._document_prefix + t for t in texts])

    def embed_query(self, text: str) -> list[float]:
        # Una consulta de usuario no puede esperar minutos: pocos reintentos y cortos.
        return self._embed([self._query_prefix + text], max_retries=2, espera_max=3.0)[0]
