"""reviews-events worker — SQS consumer fed by EventBridge rules.

Handles asset-deletion cancel path (GSI4 fan-out) and ``AgentHumanReviewNeeded``
review creation.
"""
