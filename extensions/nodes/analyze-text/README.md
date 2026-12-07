# Analyze Text

Analyzes text content (summarize, classify, extract, translate, sentiment) by invoking a model via the Models Service with a prompt compiled by the Prompt Service. Runs inline by default; set Asynchronous to submit a queued job instead, which lifts the 29-second API Gateway ceiling to the 15-minute job budget. In asynchronous mode the node emits a job handle for wait-for-async-job and, placed again after the wait, reads the finished job and emits the same analysis output as an inline run.
