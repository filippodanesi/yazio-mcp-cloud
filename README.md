# yazio-mcp-cloud

A remote deployment of the unofficial YAZIO MCP server on Railway, so that a YAZIO food diary can be used from Claude on the web, desktop and mobile as a custom connector.

## Based on yazio-mcp-server

This repository is a thin hosting wrapper around **[yazio-mcp-server](https://github.com/yazio-community/yazio-mcp-server)** by the **yazio-community** organization, licensed under the MIT License.

- All of the YAZIO logic and every tool come from that project.
- For what the tools do and how the server works, see the original README.

To run the server on your own computer, use the original project. This repository only adds what is needed to host it and connect it to claude.ai. It is an independent wrapper, not affiliated with or endorsed by the original authors or by YAZIO.

## What this repository adds

A small proxy in front of yazio-mcp-server that:

- accepts requests only on a secret path;
- adds your YAZIO credentials to each request, so claude.ai can connect without custom headers.

## Differences from the original

| | Original | This deployment |
|---|---|---|
| Where it runs | Your computer | A service you host on Railway |
| YAZIO login | Sent by the client with each request, as HTTP headers | Stored as Railway variables and added by the proxy |
| Access control | Your YAZIO login | Secret path in the URL |

## Endpoint

`https://<host>/<SECRET_PATH>/mcp` is the MCP endpoint.

## Configuration

| Variable | Required | Description |
|---|---|---|
| `YAZIO_USERNAME` | yes | Your YAZIO email. |
| `YAZIO_PASSWORD` | yes | Your YAZIO password. |
| `SECRET_PATH` | yes | Random string of at least 32 characters, letters and digits only. |

On Railway you can let the platform generate the secret by setting the value to:

```
${{secret(40, "abcdefghijklmnopqrstuvwxyz0123456789")}}
```

## Deploy on Railway

1. Go to railway.com and sign in with GitHub.
2. Choose New Project, then Deploy from GitHub repo, and pick this repository.
3. In the **Variables** tab, add `YAZIO_USERNAME`, `YAZIO_PASSWORD` and `SECRET_PATH`.
4. In Settings > Networking, click **Generate Domain**. You get an address like `something.up.railway.app`.

## Add to Claude

In Claude on the web, open **Customize > Connectors**, add a custom connector with the URL `https://<your-domain>/<SECRET_PATH>/mcp`, and choose **No sign-in** as the sign-in method.

After that the connector also works in the mobile app.

## Security

- The secret path is the only access control. Anyone who knows the full URL can read and write your YAZIO diary, so treat it as a password and never share or commit it.
- If you think it has leaked, change `SECRET_PATH` on Railway and add the connector again with the new URL.
- Your YAZIO email and password are stored as Railway variables. Never put them in the repository.
- yazio-mcp-server uses a private YAZIO API that can change or stop working without notice.

## License

yazio-mcp-server is MIT licensed; see the original repository for its license text.
