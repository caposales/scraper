# LeadHunter - Google Maps Lead Scraper Platform

## Original Problem Statement
Build an app/platform similar to Apollo.io - a custom Python scraper that hits Google Maps for any business category/location, pulls name, address, phone, website, rating, review count, crawls each website to extract owner contact email, outputs to CSV. Includes lead quality scoring and review-based sales intelligence (pain point detection mapped to service opportunities).

## Architecture
- **Backend**: FastAPI + MongoDB + Playwright (headless Chromium) + BeautifulSoup
- **Frontend**: React + Tailwind CSS + Shadcn UI
- **Scraping**: Custom Playwright-based Google Maps scraper (no API keys required)
- **Optional**: Google Places API integration (turbo mode, requires key)

## User Personas
- Solo entrepreneur / agency owner doing lead gen outreach
- Marketing agencies selling services to local businesses
- Future: Resellable SaaS for other users

## Core Requirements
- [x] Search any business category + location on Google Maps
- [x] Extract: name, address, phone, website, rating, review count
- [x] Lead quality scoring (0-100, higher = more likely needs marketing help)
- [x] Email extraction by crawling business websites
- [x] Review analysis for pain points → mapped to sellable services
- [x] CSV export with all data including pain points and service opportunities
- [x] No API keys required (custom Playwright scraper)

## What's Been Implemented (April 16, 2026)
### Backend (server.py)
- Custom Playwright Google Maps scraper (scrolls feed, visits each listing)
- Google Places API alternative (optional, when key provided)
- Email extraction via BeautifulSoup (crawls /contact, /about, /contact-us pages)
- Review analysis with 8 pain point categories (unreachable, slow response, poor website, scheduling, pricing, unprofessional, no follow-up, reputation)
- Lead scoring algorithm
- CSV export with full data
- All CRUD endpoints for jobs and leads
- Background task processing for all async operations

### Frontend (React)
- Swiss high-contrast dashboard (Cabinet Grotesk + IBM Plex Sans + JetBrains Mono)
- Sidebar: search form, quick category buttons, job history
- KPI cards: total leads, emails found, avg score, total jobs
- Dense sortable data table with all lead columns
- Expandable rows showing score breakdown + sales intelligence
- Score badges with semantic colors (green/amber/red)
- Real-time progress tracking with polling
- CSV download, email extraction, review analysis buttons

## Prioritized Backlog
### P0 (Next)
- Add pagination for large result sets (>100 leads)
- Google Places API integration (user to provide key)

### P1
- Bulk email extraction with progress bar
- Save search templates / presets
- Filter/search within results table

### P2
- Multi-user auth system for resale
- Automated scheduled scrapes (cron-style)
- CRM integration (export to HubSpot, etc.)
- Proxy rotation for avoiding Google rate limits
- Custom email templates based on pain points
