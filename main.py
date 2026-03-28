from fastapi import FastAPI
from pydantic import BaseModel
from fastapi.middleware.cors import CORSMiddleware
from fastapi import HTTPException
import json
import requests
import httpx
import asyncio

origins = [
    "http://localhost:5173",
    "*"
]

md_base_url = "https://api.mangadex.org"

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

class LoginInfo(BaseModel):
    user: str
    pw: str

async def get_after_retry(client, url, headers=None, params=None, json=None, retries=2):
    for attempt in range(retries):
        response = await client.get(url,headers=headers,params=params)

        if response.status_code == 429:
            wait_timer = float(response.headers.get("X-RateLimit-Retry-After", 
                              response.headers.get("Retry-After", 1)))
            await asyncio.sleep(wait_timer)
            continue
        return response
    return response

async def post_after_retry(client, url, headers=None, params=None, json=None, retries=2):
    for attempt in range(retries):
        response = await client.post(url,headers=headers,params=params,json=json)

        if response.status_code == 429:
            wait_timer = float(response.headers.get("X-RateLimit-Retry-After", 
                              response.headers.get("Retry-After", 1)))
            await asyncio.sleep(wait_timer)
            continue
        return response
    return response


@app.get("/")
async def read_root():
    return {"message": "Hello"}

@app.post("/api/login")
async def login(acc: LoginInfo):
    url = f"{md_base_url}/auth/login"
    payload = {"username": acc.user, "password":acc.pw}
    async with httpx.AsyncClient() as client:
        response = await client.post(url, json=payload)
        await asyncio.sleep(0.2)

    if response.status_code == 200:
        return {"token" : response.json()['token']['session']}
    else:
        raise HTTPException(status_code=401, detail="Invalid username or password")
    
async def get_followed_manga_data(headers, client):
    response = await get_after_retry(
        client,
        f"{md_base_url}/manga/status",
        headers=headers
    )    

    if response.status_code == 200:
        return response.json()["statuses"]
    else:
        print(f"Fetch failed: {response.json()}")
        raise HTTPException(status_code=502, detail="Failed to fetch manga from MangaDex. Service might be down")

async def get_followed_manga(headers,title_ids, client):
    curr_arr = []
    for i in range(0, len(title_ids), 100):
        curr_list = title_ids[i:i+100]
        response = await get_after_retry(
            client,
            f"{md_base_url}/manga",
            headers=headers,
            params={"includes[]": ["cover_art"], "ids[]": curr_list, "limit": 100}
        )

        if response.status_code == 200:
            print("Title Get Successful")
            curr_arr.extend(response.json()["data"])
        else:
            print("Title Get Unsuccesful: Status Code", response.status_code)
            print("Error", response.json())
            raise HTTPException(status_code=502, detail="Failed to fetch manga from MangaDex. Service might be down")
    return curr_arr

async def get_followed_manga_global_stats(headers,ids, client):
    curr_dict = {}
    for i in range(0, len(ids), 100):
        curr_ids = ids[i:i+100]
        response = await get_after_retry(
            client,
            f"{md_base_url}/statistics/manga",
            headers = headers,
            params = {"manga[]": curr_ids}
        )
        
        if response.status_code == 200:
            print("Statistic Get Successful")
            curr_dict = curr_dict | response.json()['statistics']
        else:
            print("Failed to fetch statistics.", response.json())
            raise HTTPException(status_code=502, detail="Failed to fetch manga from MangaDex. Service might be down")
    return curr_dict

async def get_user_statistics(headers,ids,client):
    curr_dict = {}
    for i in range(0, len(ids), 100):
        curr_ids = ids[i:i+100]
        response = await get_after_retry(
            client,
            f"{md_base_url}/rating",
            headers=headers,
            params = {"manga[]": curr_ids}
        )
        if response.status_code == 200:
            print("User Ratings Fetch Successful")
            curr_dict = curr_dict | response.json()['ratings']
        else:
            print("Failed to fetch ratings.", response.json())
            raise HTTPException(status_code=502, detail="Failed to fetch manga from MangaDex. Service might be down")
            
    return curr_dict

def get_cover_url(d):
    manga_id = d.get("id")
    rel_sect = d.get("relationships", [])
    for rel in rel_sect:
        if rel["type"] == "cover_art":
            file_name = rel.get("attributes", {}).get("fileName")
            if file_name:
                return f"https://uploads.mangadex.org/covers/{manga_id}/{file_name}.256.jpg"
    return "Unknown"

class LibraryRequest(BaseModel):
    token: str

@app.post("/api/library")
async def library(request: LibraryRequest):
    token = request.token
    headers = {
        "User-Agent": "MangaDexDashboard/1.0",
        "Authorization": f"Bearer {token}"
    }

    async with httpx.AsyncClient(timeout=10.0) as client:
        followed_manga = await get_followed_manga_data(headers, client)

        if not followed_manga:
            raise HTTPException(status_code=401, detail="Invalid username or password")

        ids=list(followed_manga.keys())

        global_ratings, user_ratings, manga = await asyncio.gather (
            get_followed_manga_global_stats(headers,ids, client),
            get_user_statistics(headers,ids, client),
            get_followed_manga(headers,ids, client)
        )

    manga_lookup = {m["id"]: m for m in manga}

    final_dict = {}

    for id in ids:
        m_data = manga_lookup.get(id, {})
        m_data_attr = m_data.get("attributes", {})
        title_sect = m_data_attr.get("title", {})
        title = title_sect.get("en") or title_sect.get("ja-ro") or title_sect.get("ko-ro") or "Unknown"
        cover_url = get_cover_url(m_data) if m_data else "Unknown"
        g_r = global_ratings.get(id, {})
        tags = m_data_attr.get("tags",[])
        tags = list(map(lambda x: x.get("attributes").get("name").get("en"), tags))
        final_dict[id] = {
            "global": g_r.get("rating", {}).get("average"),
            "user": user_ratings.get(id, {}).get("rating"),
            "title": title,
            "cover": cover_url,
            "follows": g_r.get("follows", 0),
            "pub_status": m_data_attr.get("status", "unknown"),
            "year": m_data_attr.get("year", 0),
            "content_rating": m_data_attr.get("contentRating"),
            "reading_status": followed_manga.get(id, "unknown"),
            "tags": tags
        }
    return final_dict


class RatingRequest(BaseModel):
    token: str
    id: str
    rating: int

@app.post("/api/rate")
async def rate(request: RatingRequest):
    token = request.token
    headers = {
        "User-Agent": "MangaDexDashboard/1.0",
        "Authorization": f"Bearer {token}"
    }
    id = request.id
    rating = request.rating

    data = {
        "rating": rating
    }

    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await post_after_retry(
            client,
            f"{md_base_url}/rating/{id}",
            headers=headers,
            json=data
        )

        if response.status_code == 200:
            print("Manga rating successful")
            return {"message": "Successfully rated manga", "id": id}
        else:
            print("Failed to rate manga.", response.json())
            raise HTTPException(status_code=502, detail="Failed to rate manga from MangaDex. Service might be down")


class DistributionRequest(BaseModel):
    id: str

@app.post("/api/distribution")
async def rate(request: DistributionRequest):
    headers = {
        "User-Agent": "MangaDexDashboard/1.0",
    }
    id = request.id
    async with httpx.AsyncClient(timeout=10.0) as client:
        response = await get_after_retry(
            client,
            f"{md_base_url}/statistics/manga/{id}",
            headers=headers,
        )

        data = response.json()

        if response.status_code == 200:
            print("Manga Distribution Fetch successful")
            return data.get("statistics", {}).get(id, {}).get("rating", {}).get("distribution", {})
        else:
            print("Failed to fetch rating distributions.", response.json())
            raise HTTPException(status_code=502, detail="Failed to fetch rating distributions from MangaDex. Service might be down")
