import argparse
import os
import secrets
import sys
import asyncio
import asyncpg
import redis

VALID_TIERS = ("student", "researcher", "admin")
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://Omniscient:qebVZuLhX78kuaOPHQP0y8mE3bwq@localhost:5432/multiagent")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

async def create_user(username: str, tier: str):
    if tier not in VALID_TIERS:
        print(f"Tier invalide : '{tier}'. Choisir parmi : {', '.join(VALID_TIERS)}")
        sys.exit(1)

    conn = await asyncpg.connect(DATABASE_URL)
    try:
        api_key = f"ma-{secrets.token_urlsafe(32)}"
        async with conn.transaction():
            user_id = await conn.fetchval(
                "INSERT INTO users (username, tier) VALUES ($1, $2) RETURNING id",
                username, tier
            )
            await conn.execute(
                "INSERT INTO api_keys (user_id, api_key) VALUES ($1, $2)",
                user_id, api_key
            )
        print(f"Utilisateur {username} créé avec succès !")
        print(f"   Tier    : {tier}")
        print(f"   API Key : {api_key}")
    except asyncpg.UniqueViolationError:
        print(f" L'utilisateur '{username}' existe déjà.")
    finally:
        await conn.close()

async def list_users():
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        query = """
            SELECT u.username, u.tier, u.created_at, ak.api_key 
            FROM users u
            JOIN api_keys ak ON u.id = ak.user_id
            ORDER BY u.created_at DESC
        """
        rows = await conn.fetch(query)
        if not rows:
            print("Aucun utilisateur enregistré.")
            return

        print(f"{'USERNAME':<20} {'TIER':<12} {'CRÉÉ LE':<25} {'CLÉ API (début)'}")
        print("-" * 85)
        for r in rows:
            created = r["created_at"].isoformat()[:19] if r["created_at"] else "N/A"
            key_preview = r["api_key"][:20] + "..."
            print(f"{r['username']:<20} {r['tier']:<12} {created:<25} {key_preview}")
    finally:
        await conn.close()

async def delete_user(username: str):
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        deleted = await conn.execute("DELETE FROM users WHERE username = $1", username)
        if deleted == "DELETE 0":
            print(f" Utilisateur '{username}' introuvable.")
        else:
            print(f" Utilisateur '{username}' supprimé.")
            
            r = redis.from_url(REDIS_URL, decode_responses=True)
            r.delete(f"active:{username}")
    finally:
        await conn.close()

async def set_tier(username: str, new_tier: str):
    if new_tier not in VALID_TIERS:
        print(f"Tier invalide : '{new_tier}'. Choisir parmi : {', '.join(VALID_TIERS)}")
        sys.exit(1)

    conn = await asyncpg.connect(DATABASE_URL)
    try:
        updated = await conn.execute("UPDATE users SET tier = $1 WHERE username = $2", new_tier, username)
        if updated == "UPDATE 0":
            print(f" Utilisateur '{username}' introuvable.")
        else:
            print(f" Tier de '{username}' mis à jour vers '{new_tier}'.")
    finally:
        await conn.close()

async def show_key(username: str):
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        query = """
            SELECT u.username, u.tier, u.created_at, ak.api_key 
            FROM users u
            JOIN api_keys ak ON u.id = ak.user_id
            WHERE u.username = $1
        """
        row = await conn.fetchrow(query, username)
        if not row:
            print(f" Utilisateur '{username}' introuvable.")
        else:
            print(f"Username : {row['username']}")
            print(f"Tier     : {row['tier']}")
            print(f"API Key  : {row['api_key']}")
            print(f"Créé le  : {row['created_at']}")
    finally:
        await conn.close()

# ─── CLI ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Gestion des utilisateurs de la plateforme multi-agents",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_create = subparsers.add_parser("create", help="Créer un utilisateur")
    p_create.add_argument("username")
    p_create.add_argument("tier", choices=VALID_TIERS)

    subparsers.add_parser("list", help="Lister tous les utilisateurs")

    p_delete = subparsers.add_parser("delete", help="Supprimer un utilisateur")
    p_delete.add_argument("username")

    p_tier = subparsers.add_parser("set-tier", help="Changer le tier d'un utilisateur")
    p_tier.add_argument("username")
    p_tier.add_argument("tier", choices=VALID_TIERS)

    p_show = subparsers.add_parser("show-key", help="Afficher la clé API d'un utilisateur")
    p_show.add_argument("username")

    args = parser.parse_args()

    # Exécution des fonctions asynchrones
    if args.command == "create":
        asyncio.run(create_user(args.username, args.tier))
    elif args.command == "list":
        asyncio.run(list_users())
    elif args.command == "delete":
        asyncio.run(delete_user(args.username))
    elif args.command == "set-tier":
        asyncio.run(set_tier(args.username, args.tier))
    elif args.command == "show-key":
        asyncio.run(show_key(args.username))

if __name__ == "__main__":
    main()