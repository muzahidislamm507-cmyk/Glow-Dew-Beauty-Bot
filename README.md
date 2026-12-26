# Glow & Dew Beauty RAG Bot

Glow & Dew Beauty ডেমো স্টোরের জন্য FastAPI + Gemini-ভিত্তিক RAG চ্যাটবট। বটের উত্তর `data/knowledge_base.md`-এর তথ্যের ওপর নির্ভর করে।

## ফোল্ডার
- `app/`: API, RAG এবং সিস্টেম নিয়ম
- `data/knowledge_base.md`: দোকানের অনুমোদিত তথ্য
- `tests/qa_questions.md`: ৫০টি QA প্রশ্ন ও প্রত্যাশিত আচরণ
- `static/index.html`: চ্যাট পেজ

## Windows-এ চালানো
1. Python 3.11 বা নতুন সংস্করণ ইনস্টল করুন।
2. PowerShell-এ প্রজেক্ট ফোল্ডারে যান।
3. `python -m venv .venv`
4. `\.venv\Scripts\Activate.ps1`
5. `pip install -r requirements.txt`
6. `.env.example` কপি করে `.env` নাম দিন।
7. `.env`-এ `GEMINI_API_KEY` এবং কমপক্ষে ২৪ অক্ষরের আলাদা `ADMIN_KEY` বসান।
8. `uvicorn app.main:app --reload --port 8000`
9. ব্রাউজারে `http://127.0.0.1:8000` খুলুন।

## Admin API
- `POST /reindex`: `X-Admin-Key` হেডারে ADMIN_KEY পাঠাতে হবে।
- `GET /handoffs`: `X-Admin-Key` হেডারে ADMIN_KEY পাঠাতে হবে।
- `ADMIN_KEY` অনুপস্থিত, ছোট বা placeholder হলে সার্ভার চালু হবে না।

## Render
- Docker runtime ব্যবহার করুন।
- Environment Variables-এ `GEMINI_API_KEY` এবং শক্তিশালী `ADMIN_KEY` সেট করুন।
- Persistent Disk mount path `/app/.runtime_data` ব্যবহার করুন এবং `DATA_DIR=/app/.runtime_data` দিন।
- Knowledge Base Docker image-এর `/app/data/knowledge_base.md`-এ থাকে; Persistent Disk mount করলে এটি ঢেকে যাবে না।
- ডেমোতে Persistent Disk না থাকলে সার্ভার পুনরায় চালুর পর handoff লগ ও index হারাতে পারে।

## গুরুত্বপূর্ণ সীমাবদ্ধতা
- এই ডেমোতে লাইভ অর্ডার ট্র্যাকিং বা স্বয়ংক্রিয় ইমেইল পাঠানো নেই। Handoff অনুরোধ JSONL ফাইলে সংরক্ষিত হয়।
- `RAG_MIN_RELEVANCE` একটি প্রাথমিক সীমা; বাস্তব প্রশ্ন দিয়ে পরীক্ষা করে মান ঠিক করতে হবে। এটি শতভাগ ভুল উত্তর ঠেকানোর নিশ্চয়তা নয়।
- API Key কখনো GitHub-এ commit করবেন না। `.env` ফাইল শেয়ার করবেন না।
