- **fix:** The web app now keeps up where the real-time WebSocket cannot connect
  (a private deployment, or a network that blocks it). Before, toasts never
  appeared, the notification list did not refresh, the chat did not say a launched
  workflow had finished, and comments, collections, dashboards, asset cards, an
  asset's pipeline runs and the run chain showed nothing new until a reload. Each
  of these now polls while the socket is not connected and stops as soon as it is.
- **infra:** `network.private_deployment` does not deploy the real-time WebSocket
  API (`WebsocketTransportStack`). A WebSocket API cannot be private, so it would be
  the one front door of a private deployment that still answered on the internet.
  Turning the setting on in an environment where that stack is already deployed
  leaves it behind: delete it once; `cdk deploy` does not remove it.
