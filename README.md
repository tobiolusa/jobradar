# JobRadar

A lightweight Python bot that monitors job listing feeds and instantly sends new postings to your Telegram chat. Built for freelancers who want to be first to apply.

## Features

- Monitors RSS/Atom job feeds (WordPress Jobs, WP Remote Work, and more)
- Checks Wellfound hourly for WordPress, Shopify, web and software development jobs
- Checks Google Jobs twice a day through [SerpApi](https://serpapi.com), rotating between the US, UK, Canada, Germany and Belgium (set `SERPAPI_KEY` to turn it on)
- Checks Platsbanken, the Swedish public job service, hourly for WordPress, web and software developer jobs
- Checks [JobsPipe](https://jobspipe.dev) every 15 hours for WordPress engineer and developer jobs (set `JOBSPIPE_API_KEY` to turn it on)
- Sends instant Telegram notifications for new listings
- Can also send every alert to a Telegram group (set `GROUP_CHAT_ID`)
- Tracks state between runs — no duplicate alerts
- Resilient to network errors and malformed feeds
- Easy to extend with new job sources