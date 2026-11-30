"""
/api/v1/drugs - drug information from the external openFDA REST API.

    GET /api/v1/drugs?name=ibuprofen&limit=3   200 / 404 / 422 / 502 / 504

Complements the LLM answers with official FDA label data (purpose,
indications, warnings, dosage). The drug name is validated against a strict
pattern before it is placed into the openFDA query, so it cannot inject
openFDA query syntax.
"""

from fastapi import APIRouter, HTTPException, Query, status

from app.schemas import DrugSearchOut, errors
from app.services import openfda

router = APIRouter(prefix="/api/v1/drugs", tags=["Drugs (openFDA)"])


@router.get("", response_model=DrugSearchOut, responses=errors(404, 422, 502, 504))
def search_drugs(
    name: str = Query(..., pattern=r"^[A-Za-z0-9][A-Za-z0-9 \-]{1,59}$", description="Brand or generic name",
                      examples=["ibuprofen"]),
    limit: int = Query(3, ge=1, le=10),
):
    """Look up FDA drug labels by brand or generic name."""
    results = openfda.search_drug_labels(name, limit)
    if not results:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No FDA drug label found for '{name}'")
    return {
        "query": name,
        "count": len(results),
        "source": "openFDA drug label API (https://api.fda.gov/drug/label.json)",
        "results": results,
    }
