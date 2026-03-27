from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from app.recommendation import Recommender

app = FastAPI(title="AGA Recommender API")


@app.get("/")
async def root():
    return {"message": "AGA FASTAPI!"}


class RecommendQuery(BaseModel):
    gen_ai: bool = False


@app.get('/recommend/{cliente_id}')
async def recommend(cliente_id: str, gen_ai: bool = False):
    """Devuelve recomendaciones para un cliente usando reglas básicas y contexto externo.

    - Carga datos desde CSVs con DuckDB (lectura directa)
    - Añade contexto de clima si hay coordenadas del cliente
    - Si `gen_ai=True` intentará generar un argumento de venta (si está configurada la API key)
    """
    try:
        rec = Recommender()
        result = rec.recommend(cliente_id, use_gen=gen_ai)
        if not result:
            raise HTTPException(status_code=404, detail="Cliente no encontrado o sin datos")
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))