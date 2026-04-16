# LeadHunter - Google Maps Lead Scraper Platform

## Original Problem Statement
Build an app/platform similar to Apollo.io - a custom Python scraper that hits Google Maps for any business category/location, pulls name, address, phone, website, rating, review count, crawls each website to extract owner contact email, outputs to CSV. Includes lead quality scoring, review-based sales intelligence, email outreach, and CRM pipeline.

## Architecture
- **Backend**: FastAPI + MongoDB + Playwright (headless Chromium) + BeautifulSoup + Resend
- **Frontend**: React + Tailwind CSS + Shadcn UI
- **Scraping**: Custom Playwright-based Google Maps scraper (no API keys required)
- **Email**: Resend API for cold outreach with auto-generated personalized emails
- **Optional**: Google Places API integration (turbo mode, requires key)
- **Scheduling**: Asyncio background loop for recurring scrape jobs

## What's Been Implemented

### Phase 1 - Core Scraping
- Custom Playwright Google Maps scraper
- Email extraction via website crawling
- Lead quality scoring (0-100)
- Review pain point analysis (8 categories -> service opportunities)
- CSV export with all data

### Phase 2 - Filters, Pagination, Schedules
- Result filtering/search with dropdowns
- Pagination (25/50/100 per page)
- Scheduled recurring scrape jobs (daily/weekly/monthly)

### Phase 3 - Multi-City & Pipeline
- Multi-location batch scraping (up to 10 cities)
- Lead pipeline status tracking (New/Contacted/Interested/Won/Lost)

### Phase 4 - Email Outreach, Duplicates, Notes
- Resend email integration for cold outreach
- Auto-generated personalized emails based on pain points and score reasons
- Editable subject/body before sending
- Auto-mark as "Contacted" on send
- Manual notes field per lead (call logs, meeting notes, follow-ups)
- Duplicate lead detection across jobs (matched by phone or name+address)
- DUP badge on duplicate leads with source job reference

## Prioritized Backlog
### P0
- Add custom domain to Resend for real outreach (currently test mode)
- Google Places API key for turbo mode

### P1
- Email open/click tracking
- Bulk email sending (send to all leads with email)
- Competitive benchmarking (compare lead vs local competitors)

### P2
- Multi-user auth for SaaS resale
- CRM export (HubSpot, Salesforce)
- White-label branding
