"""Reviews infra package (AWS adapters).

Repositories (DynamoDB), the OpenSearch search gateway, the Step Functions
task-token callback module and the EventBridge Scheduler adapter. Packaged into the ``domain-reviews`` Lambda
layer as the bare ``infra`` package. May import ``domain`` models; never imports
``api``/``workers``.
"""
