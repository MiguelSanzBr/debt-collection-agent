from datetime import date

from collector.domain.money import Money


class MockPayment:
    async def create_charge(self, agreement_id: str, amount: Money, due: date) -> str:
        return f"00020126580014br.gov.bcb.pix{agreement_id}"
