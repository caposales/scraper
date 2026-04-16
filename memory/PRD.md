# LeadHunter - Google Maps Lead Scraper Platform

## Original Problem Statement
Build an app/platform similar to Apollo.io - a custom Python scraper that hits Google Maps for any business category/location, pulls name, address, phone, website, rating, review count, crawls each website to extract owner contact email, outputs to CSV. Includes lead quality scoring and review-based sales intelligence (pain point detection mapped to service opportunities).

## Architecture
- **Backend**: FastAPI + MongoDB + Playwright (headless Chromium) + BeautifulSoup
- **Frontend**: React + Tailwind CSS + Shadcn UI
- **Scraping**: Custom Playwright-based Google Maps scraper (no API keys required)
- **Optional**: Google Places API integration (turbo mode, requires key)
- **Scheduling**: Asyncio background loop for recurring scrape jobs

## What's Been Implemented

### Phase 1 (April 16, 2026)
- [x] Custom Playwright Google Maps scraper (54 leads scraped in first test)
- [x] Email extraction via website crawling
- [x] Lead quality scoring (0-100)
- [x] Review pain point analysis (8 categories → service opportunities)
- [x] CSV export with all data
- [x] Swiss high-contrast dashboard UI

### Phase 2 (April 16, 2026)
- [x] **Result filtering/search** - Search by name/address/phone/email + score/email/website dropdowns
- [x] **Pagination** - 25/50/100 per page with full page navigation controls
- [x] **Scheduled/recurring scrape jobs** - Daily/weekly/monthly with enable/disable toggle
- [x] Schedule management UI (dialog + sidebar section with switches)
- [x] Background scheduler loop (checks every 60 seconds)

## Prioritized Backlog
### P0 (Next)
- Google Places API integration (user to provide key for turbo mode)
- Auto-generated cold outreach scripts based on pain points

### P1
- Lead pipeline / status tracking (New → Contacted → Interested → Closed)
- Multi-location batch scraping (same category across multiple cities)
- Duplicate lead detection across jobs

### P2
- Multi-user auth for SaaS resale
- CRM export (HubSpot, Salesforce)
- Email outreach automation
- Google Business Profile quality audit
