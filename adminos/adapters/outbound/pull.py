from adminos.adapters.outbound import AdapterResult, DeliveryJob, DeliveryOutcome


class PullAdapter:
    """Hamilton and Devin poll /agent/v1/inbox; the delivery row is the notification."""

    name = "pull"

    async def deliver(self, job: DeliveryJob) -> AdapterResult:
        return AdapterResult(DeliveryOutcome.NOTIFIED)
