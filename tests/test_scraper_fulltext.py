import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aerovyu.agents.data_intake.web_scraper import WebScraperAgent, ArticleTextParser


class TestWebScraperFullText(unittest.TestCase):
    def setUp(self):
        self.bus = MagicMock()
        self.bus.register = AsyncMock()
        self.bus.unregister = AsyncMock()
        self.bus.send_message = MagicMock()  # synchronous call inside BaseAgent
        self.bus.get_queue = AsyncMock(return_value=asyncio.Queue())
        self.bus.discover = AsyncMock(return_value=[])

        self.token_authority = MagicMock()
        self.token_authority.create_token = MagicMock(return_value="mock-token")

    def test_article_text_parser(self):
        """ArticleTextParser should extract title and <p> text content, ignoring script/style boilerplate."""
        html = """
        <html>
            <head>
                <title>Test Article Title</title>
                <style>body { font-size: 14px; }</style>
            </head>
            <body>
                <header>Header content here</header>
                <nav>Navigation bar</nav>
                <article>
                    <p>First paragraph contents.</p>
                    <p>Second paragraph contents.</p>
                </article>
                <script>console.log("script block");</script>
                <footer>Footer notes</footer>
            </body>
        </html>
        """
        parser = ArticleTextParser()
        parser.feed(html)
        self.assertEqual(parser.title_text, "Test Article Title")
        self.assertEqual(parser.get_parsed_content(), "First paragraph contents.\n\nSecond paragraph contents.")

    def test_parse_rss_feed(self):
        """_parse_rss_feed should parse RSS XML and return list of article links."""
        async def run_test():
            agent = WebScraperAgent("agent-scraper", self.bus, self.token_authority)
            xml_content = """<?xml version="1.0" encoding="UTF-8" ?>
            <rss version="2.0">
                <channel>
                    <title>Test RSS Channel</title>
                    <link>http://example.com</link>
                    <item>
                        <title>Article 1</title>
                        <link>http://example.com/art1</link>
                    </item>
                    <item>
                        <title>Article 2</title>
                        <link>http://example.com/art2</link>
                    </item>
                </channel>
            </rss>
            """
            links = agent._parse_rss_feed(xml_content)
            self.assertEqual(len(links), 2)
            self.assertEqual(links[0], "http://example.com/art1")
            self.assertEqual(links[1], "http://example.com/art2")
        
        asyncio.run(run_test())

    @patch("urllib.request.urlopen")
    def test_process_rss_full_text_fetch(self, mock_urlopen):
        """Scraper process should fetch top 3 links from RSS and return concatenated text."""
        # Setup mock responses for urllib urlopen:
        mock_rss_response = MagicMock()
        mock_rss_response.getcode.return_value = 200
        mock_rss_response.read.return_value = b"""<?xml version="1.0"?>
        <rss version="2.0">
            <channel>
                <item><link>http://example.com/art1</link></item>
                <item><link>http://example.com/art2</link></item>
                <item><link>http://example.com/art3</link></item>
            </channel>
        </rss>
        """
        mock_rss_response.info.return_value = {"Content-Type": "application/rss+xml"}
        mock_rss_response.__enter__.return_value = mock_rss_response

        mock_art1_response = MagicMock()
        mock_art1_response.getcode.return_value = 200
        mock_art1_response.read.return_value = b"<html><head><title>Art 1</title></head><body><p>Text of art 1.</p></body></html>"
        mock_art1_response.info.return_value = {"Content-Type": "text/html"}
        mock_art1_response.__enter__.return_value = mock_art1_response

        mock_art2_response = MagicMock()
        mock_art2_response.getcode.return_value = 200
        mock_art2_response.read.return_value = b"<html><head><title>Art 2</title></head><body><p>Text of art 2.</p></body></html>"
        mock_art2_response.info.return_value = {"Content-Type": "text/html"}
        mock_art2_response.__enter__.return_value = mock_art2_response

        mock_art3_response = MagicMock()
        mock_art3_response.getcode.return_value = 200
        mock_art3_response.read.return_value = b"<html><head><title>Art 3</title></head><body><p>Text of art 3.</p></body></html>"
        mock_art3_response.info.return_value = {"Content-Type": "text/html"}
        mock_art3_response.__enter__.return_value = mock_art3_response

        mock_urlopen.side_effect = [
            mock_rss_response,
            mock_art1_response,
            mock_art2_response,
            mock_art3_response
        ]

        async def run_test():
            agent = WebScraperAgent("agent-scraper", self.bus, self.token_authority)
            # Send message to Scraper Agent
            msg = {
                "sender": "caller",
                "receiver": "agent-scraper",
                "correlation_id": "corr-rss-e2e",
                "token": "mock-token",
                "type": "data.scrape",
                "payload": {
                    "url": "http://example.com/feed.xml",
                    "action": "fetch",
                    "fallbacks": ["http://example.com/feed-backup.xml"]
                }
            }

            # Capture responses
            captured_replies = []
            async def capture_send(recv, m):
                captured_replies.append(m)

            self.bus.send_message = capture_send

            # Overwrite content filter to bypass filter routing and act transparently
            agent._filter_and_respond = AsyncMock(side_effect=agent._filter_and_respond)

            await agent.process(msg)

            replies_to_caller = [r for r in captured_replies if r.get("receiver") == "caller"]
            self.assertEqual(len(replies_to_caller), 1)
            reply = replies_to_caller[0]
            self.assertEqual(reply["payload"]["status"], "success")
            
            # Check combined text contains paragraphs of all top 3 articles
            combined_text = reply["payload"]["text"]
            self.assertIn("--- Article 1 ---", combined_text)
            self.assertIn("Title: Art 1", combined_text)
            self.assertIn("Text of art 1.", combined_text)
            self.assertIn("--- Article 2 ---", combined_text)
            self.assertIn("Title: Art 2", combined_text)
            self.assertIn("Text of art 2.", combined_text)
            self.assertIn("--- Article 3 ---", combined_text)
            self.assertIn("Title: Art 3", combined_text)
            self.assertIn("Text of art 3.", combined_text)

        asyncio.run(run_test())


if __name__ == "__main__":
    unittest.main()
