
import asyncio
from gemini import get_ai_response

async def main():
    answer = await get_ai_response(
        "Hello FoodOps AI! Introduce yourself."
    )

    print("\nFoodOps AI Response:\n")
    print(answer)

asyncio.run(main())
