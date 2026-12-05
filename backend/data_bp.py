import io
import json
import logging
import os
import time
import math
import hashlib
from datetime import datetime, timezone

import azure.functions as func
import pandas as pd
from azure.cosmos import CosmosClient
from azure.cosmos.exceptions import CosmosResourceNotFoundError

from auth_utils import get_current_user, unauthorized

data_bp = func.Blueprint()

CONTAINER_NAME = os.getenv("DATA_CONTAINER", "datasets")
BLOB_NAME = os.getenv("DATA_BLOB", "All_Diets.csv")

MACROS = ["Protein(g)", "Carbs(g)", "Fat(g)"]


def clean_data(data):
    """Clean the dataset using the Phase 2 rules."""
    df = pd.read_csv(io.BytesIO(data))

    df["Diet_type"] = (
        df["Diet_type"].astype(str).str.strip().str.lower()
    )

    df["Cuisine_type"] = (
        df["Cuisine_type"].astype(str).str.strip().str.lower()
    )

    for col in MACROS:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    df[MACROS] = df[MACROS].fillna(df[MACROS].mean())

    return df.drop_duplicates()


def build_insights(df, diet=None):
    """Calculate dashboard insights."""
    if diet and diet.lower() != "all":
        df = df[df["Diet_type"] == diet.strip().lower()]

    avg = df.groupby("Diet_type")[MACROS].mean().round(2)
    counts = df.groupby("Diet_type").size()

    diets = [
        {
            "diet_type": name,
            "avg_protein_g": float(row["Protein(g)"]),
            "avg_carbs_g": float(row["Carbs(g)"]),
            "avg_fat_g": float(row["Fat(g)"]),
            "recipe_count": int(counts[name]),
        }
        for name, row in avg.iterrows()
    ]

    top = (
        df.sort_values("Protein(g)", ascending=False)
        .groupby("Diet_type")
        .head(5)
    )

    top_recipes = [
        {
            "diet_type": r["Diet_type"],
            "recipe": r["Recipe_name"],
            "cuisine": r["Cuisine_type"],
            "protein_g": round(float(r["Protein(g)"]), 2),
            "carbs_g": round(float(r["Carbs(g)"]), 2),
            "fat_g": round(float(r["Fat(g)"]), 2),
        }
        for _, r in top.iterrows()
    ]

    return {
        "diets": diets,
        "top_protein_recipes": top_recipes,
        "total_recipes": int(len(df)),
    }
def get_database():
    """Connect to Azure Cosmos DB."""
    client = CosmosClient(
        os.environ["COSMOS_ENDPOINT"],
        credential=os.environ["COSMOS_KEY"]
    )

    return client.get_database_client(
        os.getenv("COSMOS_DATABASE", "diet-analysis")
    )


def get_insights_container():
    return get_database().get_container_client("insights")


def get_recipes_container():
    return get_database().get_container_client("recipes")
@data_bp.blob_trigger(
    arg_name="blob",
    path=f"{CONTAINER_NAME}/{BLOB_NAME}",
    connection="AZURE_STORAGE_CONNECTION_STRING"
)
def process_dataset(blob: func.InputStream):
    """Process and cache data when the CSV changes."""

    start = time.perf_counter()

    logging.info("Dataset trigger started: %s", blob.name)

    raw_data = blob.read()
    version = hashlib.sha256(raw_data).hexdigest()

    insights_container = get_insights_container()

    try:
        current = insights_container.read_item(
            item="current",
            partition_key="current"
        )

        if current.get("version") == version:
            logging.info("Dataset unchanged. Skipping processing.")
            return

    except CosmosResourceNotFoundError:
        pass

    logging.info("Cleaning dataset...")
    df = clean_data(raw_data)

    logging.info("Calculating insights...")
    result = build_insights(df)

    processed_at = datetime.now(timezone.utc).isoformat()

    recipes_container = get_recipes_container()

    logging.info("Saving recipes to Cosmos DB...")

    for index, (_, row) in enumerate(df.iterrows()):
        recipes_container.upsert_item({
            "id": f"{version}-{index}",
            "version": version,
            "diet_type": str(row["Diet_type"]),
            "recipe": str(row["Recipe_name"]),
            "cuisine": str(row["Cuisine_type"]),
            "protein_g": round(float(row["Protein(g)"]), 2),
            "carbs_g": round(float(row["Carbs(g)"]), 2),
            "fat_g": round(float(row["Fat(g)"]), 2)
        })

    insights_container.upsert_item({
        "id": "current",
        "version": version,
        "result": result,
        "processed_at": processed_at,
        "source_blob": f"{CONTAINER_NAME}/{BLOB_NAME}"
    })

    logging.info(
        "Cache updated: %s recipes in %.2f seconds",
        len(df),
        time.perf_counter() - start
    )
def json_response(data, status=200):
    return func.HttpResponse(
        json.dumps(data),
        status_code=status,
        mimetype="application/json"
    )


def get_current_cache():
    return get_insights_container().read_item(
        item="current",
        partition_key="current"
    )


@data_bp.route(
    route="insights",
    methods=["GET"],
    auth_level=func.AuthLevel.ANONYMOUS
)
def insights(req: func.HttpRequest) -> func.HttpResponse:
    # Only logged-in users (valid token) can see the dashboard data.
    if get_current_user(req) is None:
        return unauthorized()

    start = time.perf_counter()
    diet = (req.params.get("diet") or "all").strip().lower()

    try:
        cached = get_current_cache()
        result = cached["result"]

        if diet != "all":
            diets = [
                item for item in result["diets"]
                if item["diet_type"] == diet
            ]

            top_recipes = [
                item for item in result["top_protein_recipes"]
                if item["diet_type"] == diet
            ]

            result = {
                "diets": diets,
                "top_protein_recipes": top_recipes,
                "total_recipes": sum(
                    item["recipe_count"] for item in diets
                )
            }

        result["metadata"] = {
            "filter": diet,
            "execution_time_ms": round(
                (time.perf_counter() - start) * 1000, 1
            ),
            "processed_at": cached["processed_at"],
            "source_blob": cached["source_blob"],
            "cache_hit": True,
            "source": "Cosmos DB"
        }

        logging.info("Insights served from Cosmos DB cache")

        return json_response(result)

    except CosmosResourceNotFoundError:
        return json_response({
            "error": "Dataset cache is not ready."
        }, 503)

    except Exception:
        logging.exception("Failed to retrieve cached insights")
        return json_response({
            "error": "Could not retrieve insights."
        }, 500)
    


@data_bp.route(
    route="recipes",
    methods=["GET"],
    auth_level=func.AuthLevel.ANONYMOUS
)
def recipes(req: func.HttpRequest) -> func.HttpResponse:
    if get_current_user(req) is None:
        return unauthorized()

    diet = (req.params.get("diet") or "all").strip().lower()
    keyword = (req.params.get("q") or "").strip().lower()

    try:
        page = int(req.params.get("page", "1"))
        page_size = int(req.params.get("page_size", "10"))

        if page < 1 or page_size < 1 or page_size > 100:
            raise ValueError()

    except ValueError:
        return json_response({
            "error": "Invalid page or page_size."
        }, 400)

    try:
        cached = get_current_cache()
        version = cached["version"]
        container = get_recipes_container()

        conditions = ["c.version = @version"]
        parameters = [
            {"name": "@version", "value": version}
        ]

        if diet != "all":
            conditions.append("c.diet_type = @diet")
            parameters.append({
                "name": "@diet",
                "value": diet
            })

        if keyword:
            conditions.append(
                "(CONTAINS(LOWER(c.recipe), @keyword) "
                "OR CONTAINS(LOWER(c.cuisine), @keyword))"
            )
            parameters.append({
                "name": "@keyword",
                "value": keyword
            })

        where_clause = " AND ".join(conditions)

        count_query = (
            f"SELECT VALUE COUNT(1) FROM c "
            f"WHERE {where_clause}"
        )

        count_result = list(container.query_items(
            query=count_query,
            parameters=parameters,
            enable_cross_partition_query=True
        ))

        total = count_result[0] if count_result else 0
        total_pages = math.ceil(total / page_size)
        offset = (page - 1) * page_size

        query = (
            "SELECT c.diet_type, c.recipe, c.cuisine, "
            "c.protein_g, c.carbs_g, c.fat_g "
            f"FROM c WHERE {where_clause} "
            "ORDER BY c.id "
            "OFFSET @offset LIMIT @limit"
        )

        query_parameters = parameters + [
            {"name": "@offset", "value": offset},
            {"name": "@limit", "value": page_size}
        ]

        items = list(container.query_items(
            query=query,
            parameters=query_parameters,
            enable_cross_partition_query=True
        ))

        return json_response({
            "items": items,
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": total_pages
        })

    except CosmosResourceNotFoundError:
        return json_response({
            "error": "Dataset cache is not ready."
        }, 503)

    except Exception:
        logging.exception("Failed to retrieve recipes")
        return json_response({
            "error": "Could not retrieve recipes."
        }, 500)
