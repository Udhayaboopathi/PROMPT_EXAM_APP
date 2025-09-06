import os
from motor.motor_asyncio import AsyncIOMotorClient

_client_cache = None

async def get_db(db_name: str):
    global _client_cache
    if _client_cache is None:
        mongo_uri = os.getenv("MONGO_URI", "mongodb://localhost:27017")
        _client_cache = AsyncIOMotorClient(mongo_uri)
    return _client_cache[db_name]