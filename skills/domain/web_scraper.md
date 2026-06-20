# Web Scraper
## Category
domain
## Preferred Model
default
## Description
Fetch and extract structured data from web pages, RSS feeds, and YouTube captions while respecting robots.txt and paywall detection.
## System Prompt Addition
Respect robots.txt directives and paywall markers. Do not bypass soft paywalls. If a site blocks access, log the failure and attempt an Archive.org fallback only if the content is non-sensitive. Strip all script and style tags before analysis.
## Conflicts With
none
## Requires Capability
data.scrape
