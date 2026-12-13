from pathlib import Path
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import crawl_trojan
import crawler


class TestCrawlTrojan(unittest.TestCase):
    def test_url_decodes_credentials_and_sets_up_websocket_tls(self):
        config = crawl_trojan.trojan_config(
            "trojan://pa%40ss@example.test:8443?type=ws&path=%2Fsocket"
            "&host=site.example.test&sni=tls.example.test#label"
        )
        outbound = config["outbounds"][0]
        self.assertEqual(outbound["server_port"], 8443)
        self.assertEqual(outbound["password"], "pa@ss")
        self.assertEqual(outbound["tls"], {"enabled": True, "server_name": "tls.example.test"})
        self.assertEqual(outbound["transport"], {
            "type": "ws", "path": "/socket", "headers": {"Host": "site.example.test"},
        })
        self.assertEqual(config["inbounds"][0]["listen"], "127.0.0.1")

    def test_invalid_port_error_does_not_include_credentials(self):
        with self.assertRaises(ValueError) as error:
            crawl_trojan.trojan_config("trojan://test-private-token@example.test:invalid")
        self.assertNotIn("test-private-token", str(error.exception))
        self.assertIsNone(error.exception.__cause__)

    def test_child_receives_local_socks_address_and_cleans_up(self):
        with patch.dict("os.environ", {"CRAWLER_TROJAN_URL": "trojan://dummy@example.test"}, clear=True), \
             patch.object(crawl_trojan, "install_client", return_value="sing-box"), \
             patch.object(crawl_trojan, "wait_for_socks") as wait, \
             patch("crawl_trojan.subprocess.Popen") as popen, \
             patch("crawl_trojan.subprocess.call", return_value=17) as call:
            self.assertEqual(crawl_trojan.run(["python", "py/crawler.py"]), 17)

        self.assertEqual(call.call_args.kwargs["env"], {"CRAWLER_PROXY_URL": "socks5h://127.0.0.1:10808"})
        self.assertNotIn("CRAWLER_TROJAN_URL", popen.call_args.kwargs["env"])
        wait.assert_called_once_with(popen.return_value)
        popen.return_value.terminate.assert_called_once()
        popen.return_value.wait.assert_called_once_with(timeout=5)

    def test_unconfigured_runner_calls_crawler_directly(self):
        with patch.dict("os.environ", {}, clear=True), \
             patch.object(crawl_trojan, "install_client") as install, \
             patch("crawl_trojan.subprocess.call", return_value=0) as call:
            self.assertEqual(crawl_trojan.run(["python", "py/crawler.py"]), 0)
        install.assert_not_called()
        call.assert_called_once_with(["python", "py/crawler.py"], env={})

    def test_diagnostic_reports_category_without_logging_the_node(self):
        client_log = "connection: dial tcp private-node.example.test:443: network is unreachable"
        with patch.object(Path, "read_text", return_value=client_log), patch("builtins.print") as output:
            crawl_trojan.report_sing_box_error(Path("sing-box.log"))
        output.assert_called_once_with("sing-box 诊断：网络或路由不可达。", flush=True)

    def test_node_dns_error_does_not_print_the_configured_hostname(self):
        outbound = {"server": "private-node.example.test", "server_port": 443, "tls": {}}
        with patch("crawl_trojan.socket.create_connection", side_effect=socket.gaierror), \
             patch("builtins.print") as output:
            crawl_trojan.report_node_connection(outbound)
        output.assert_called_once_with("节点诊断：runner 无法解析代理节点的域名。", flush=True)

    def test_crawler_passes_socks_only_to_its_own_requests(self):
        proxy = "socks5h://127.0.0.1:10808"
        args = SimpleNamespace(proxy=False, port=0)
        response = requests.Response()
        response.status_code = 200
        response._content = b"index"
        with patch.dict("os.environ", {"CRAWLER_PROXY_URL": proxy}, clear=True), \
             patch("crawler.requests.get", return_value=response) as get:
            self.assertEqual(crawler.http_request(args, crawler.HOME_URL, page=9), "index")
        self.assertEqual(get.call_args.kwargs["proxies"], {"http": proxy, "https": proxy})
        self.assertEqual(get.call_args.kwargs["params"], {"p": 9})
