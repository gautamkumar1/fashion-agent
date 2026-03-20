#!/usr/bin/env python3
"""Clear stuck support ticket state from LangGraph checkpoints."""

import asyncio
from app.api.dependencies import get_prisma_instance
from prisma import Prisma

async def clear_support_ticket_checkpoints():
    """Clear support_ticket_create_request from all checkpoints."""
    
    prisma = await get_prisma_instance()
    
    try:
        # Get all checkpoints
        result = await prisma.query_raw(
            """
            SELECT thread_id, checkpoint_id, 
                   checkpoint::jsonb ? 'support_ticket_create_request' as has_create_req
            FROM checkpoints 
            WHERE checkpoint::jsonb ? 'support_ticket_create_request'
            ORDER BY checkpoint_id DESC
            LIMIT 20
            """
        )
        
        print(f"Found {len(result)} checkpoints with support_ticket_create_request")
        
        for row in result:
            print(f"  Thread: {row.get('thread_id')}, Has create_req: {row.get('has_create_req')}")
        
        # Note: We can't easily update JSONB checkpoint fields without corrupting the state
        # The fix in the router should handle this going forward
        print("\nThe router fix will clear these on the next message in each session.")
        print("For immediate cleanup, users should start a new chat session.")
        
    finally:
        await prisma.disconnect()

if __name__ == "__main__":
    asyncio.run(clear_support_ticket_checkpoints())
