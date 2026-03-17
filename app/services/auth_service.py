"""Auth business logic: register and authenticate users."""

from typing import Optional
from prisma import Prisma

from app.schemas.auth import UserCreate, UserOut
from app.core.security import get_password_hash, verify_password


async def register(prisma: Prisma, user_in: UserCreate) -> UserOut:
    """Create new chatbot_user. Raises ValueError if email already registered.

    Also tries to link customer_id to the matching UUID in the business `users` table.
    """
    existing = await prisma.user.find_unique(where={"email": user_in.email})
    if existing:
        raise ValueError("Email already registered")

    hashed_password = get_password_hash(user_in.password)

    # Try to find matching UUID in the business `users` table by email
    business_user = await prisma.users.find_first(where={"email": user_in.email})
    customer_id = str(business_user.id) if business_user else None

    user = await prisma.user.create(
        data={
            "email": user_in.email,
            "hashed_password": hashed_password,
            "name": user_in.name,
            "customerId": customer_id,
        }
    )

    return UserOut(
        id=user.id,
        email=user.email,
        name=user.name,
        customer_id=user.customerId,
    )


async def authenticate(
    prisma: Prisma,
    email: str,
    password: str,
) -> Optional[UserOut]:
    """Authenticate user by email and password."""
    user = await prisma.user.find_unique(where={"email": email})

    if not user:
        return None

    if not verify_password(password, user.hashed_password):
        return None

    return UserOut(
        id=user.id,
        email=user.email,
        name=user.name,
        customer_id=user.customerId,
    )
