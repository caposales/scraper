# LeadHunter - Google Maps Lead Scraper Platform

## Original Problem Statement
Build an app/platform similar to Apollo.io - a custom Python scraper that hits Google Maps for any business category/location, pulls name, address, phone, website, rating, review count, crawls each website to extract owner contact email, outputs to CSV. Includes lead quality scoring and review-based sales intelligence.

## Architecture
- **Backend**: FastAPI + MongoDB + Playwright (headless Chromium) + BeautifulSoup
- **Frontend**: React + Tailwind CSS + Shadcn UI
- **Scraping**: Custom Playwright-based Google Maps scraper (no API keys required)
- **Optional**: Google Places API integration (turbo mode, requires key)
- **Scheduling**: Asyncio background loop for recurring scrape jobs

## What's Been Implemented

### Phase 1 - Core Scraping (April 16, 2026)
- [x] Custom Playwright Google Maps scraper (54 leads scraped in first test)
- [x] Email extraction via website crawling
- [x] Lead quality scoring (0-100)
- [x] Review pain point analysis (8 categories -> service opportunities)
- [x] CSV export with all data
- [x] Swiss high-contrast dashboard UI

### Phase 2 - Filters, Pagination, Schedules (April 16, 2026)
- [x] Result filtering/search (text search + score/email/website/pipeline dropdowns)
- [x] Pagination (25/50/100 per page with full page navigation)
- [x] Scheduled/recurring scrape jobs (daily/weekly/monthly with toggle)

### Phase 3 - Multi-City & Pipeline (April 16, 2026)
- [x] Multi-location batch scraping (same category across up to 10 cities)
- [x] Lead pipeline status tracking (New -> Contacted -> Interested -> Closed Won/Lost)
- [x] Pipeline filter in filter bar
- [x] Pipeline status in CSV export
- [x] MULTI-CITY toggle in sidebar with add/remove location inputs

## Prioritized Backlog
### P0
- Google Places API key for turbo mode
- Auto-generated cold outreach scripts based on pain points

### P1
- Duplicate lead detection across jobs
- Multi-user auth for SaaS resale
- CRM export (HubSpot, Salesforce)

### P2
- Email outreach automation
- Google Business Profile quality audit
- Competitive analysis / benchmarking
