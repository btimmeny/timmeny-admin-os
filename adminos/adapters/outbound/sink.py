from adminos.adapters.outbound import AdapterResult, DeliveryJob, DeliveryOutcome


class SinkAdapter:
    """system:pilot: accepts synthetic pilot notices and touches nothing else."""

    name = "sink"

    async def deliver(self, job: DeliveryJob) -> AdapterResult:
        return AdapterResult(DeliveryOutcome.DELIVERED)
