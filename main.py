from fastapi import FastAPI, HTTPException
from fastapi import Query
from dotenv import load_dotenv

from app.recommendation import Recommender

load_dotenv()

app = FastAPI(title="AGA Recommender API")


@app.get("/")
async def root():
    return {"message": "AGA FastAPI is running"}


@app.get('/recommend/{customer_id}')
async def recommend(
    customer_id: str,
    use_generative_ai: bool = Query(default=False, alias="gen_ai"),
):
    """Return recommendations for a customer using business rules and external context.

    - Loads data from Azure SQL tables
    - Adds weather context if customer coordinates are available
    - If `gen_ai=true`, tries to generate a sales argument (if API key is configured)
    """
    try:
        recommender = Recommender()
        recommendation_result = recommender.recommend(
            customer_id,
            use_generative_ai=use_generative_ai,
        )
        if not recommendation_result:
            raise HTTPException(status_code=404, detail="Customer not found or no data available")
        return recommendation_result
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(status_code=500, detail=str(error))
