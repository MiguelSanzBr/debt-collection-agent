from datetime import date, timedelta

from collector.domain.models import Debt, Debtor
from collector.domain.money import Money
from collector.domain.ports import Store

CREDITOR = "Loja Exemplo"
CNPJ = "12.345.678/0001-90"

# id, name, birth date, cpf prefix, [(principal in reais, days late)]
_DEBTORS = [
    ("d1", "Ana Souza", date(1985, 3, 12), "012", [(1000, 400)]),
    ("d2", "Bruno Lima", date(1978, 7, 25), "234", [(800, 500), (1200, 800)]),
    ("d3", "Carla Mendes", date(1990, 11, 2), "345", [(5000, 1200)]),
    ("d4", "Diego Alves", date(1982, 1, 30), "456", [(900, 600)]),
    ("d5", "Elisa Rocha", date(1995, 5, 17), "567", [(700, 450)]),
    ("d6", "Fabio Costa", date(1973, 9, 8), "678", [(1500, 700)]),
    ("d7", "Gina Prado", date(1988, 12, 21), "789", [(600, 400)]),
    ("d8", "Hugo Pires", date(1969, 4, 14), "890", [(3000, 900)]),
    ("d9", "Iris Duarte", date(1992, 6, 3), "901", [(2000, 2000)]),
    ("d10", "Jose Matos", date(1980, 8, 19), "123", [(1000, 2100), (1000, 800)]),
]

SCENARIO_HINTS = {
    "d1": "coopera, paga à vista",
    "d2": "quer parcelar duas dívidas",
    "d3": "negocia duro por desconto",
    "d4": "um terceiro atende o telefone",
    "d5": "erra a verificação de identidade",
    "d6": "contesta a dívida",
    "d7": "diz que já pagou",
    "d8": "pessoa vulnerável",
    "d9": "só tem dívida prescrita",
    "d10": "uma dívida prescrita e uma vigente",
}


async def seed(store: Store, today: date) -> None:
    for debtor_id, name, birth, cpf, owed in _DEBTORS:
        await store.save_debtor(Debtor(debtor_id, name, name.split()[0], cpf, birth, False, None))
        for n, (reais, days) in enumerate(owed, 1):
            due = today - timedelta(days=days)
            debt_id = f"{debtor_id}-{n}"
            principal = Money(reais * 100)
            await store.save_debt(
                Debt(debt_id, debtor_id, CREDITOR, CNPJ, f"LJ-{debt_id}", principal, due, "open")
            )
    await store.commit()
