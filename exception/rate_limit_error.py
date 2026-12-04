class RateLimitError(Exception):
    """The user sent more requests than the budget of the route allows.

    ``retry_after`` is the number of seconds until the budget is full again.
    """

    def __init__(self, retry_after: int, limit: int, count: int, budget: str):
        super().__init__("Limite de requisições atingido")
        self.retry_after = retry_after
        self.limit = limit
        self.count = count
        self.budget = budget
