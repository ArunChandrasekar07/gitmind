<div align="center">

<img src="https://raw.githubusercontent.com/ArunChandrasekar07/gitmind/main/frontend/public/seo.png" width="120" alt="GitMind Logo"/>

# 🧠 GitMind

### Understand Any Codebase, Instantly.

**AI-powered repository intelligence — commit analysis, risk detection, and engineering insights for any public GitHub repository.**

<br/>

<img src="https://readme-typing-svg.demolab.com?font=JetBrains+Mono&weight=600&size=20&duration=2600&pause=900&color=FFB020&center=true&vCenter=true&width=900&lines=Commit+Intelligence;Risk+Detection;Repository+Health+Scoring;Built+for+Engineers+and+Teams" />

<br/><br/>

<a href="https://gitmindai.vercel.app">
<img src="https://img.shields.io/badge/🚀%20Live%20Demo-GitMind-FFB020?style=for-the-badge"/>
</a>

<a href="https://github.com/ArunChandrasekar07/gitmind">
<img src="https://img.shields.io/badge/GitHub-Repository-181717?style=for-the-badge&logo=github&logoColor=white"/>
</a>

<br/><br/>

<img src="https://img.shields.io/github/stars/ArunChandrasekar07/gitmind?style=for-the-badge&label=Stars"/>
<img src="https://img.shields.io/github/forks/ArunChandrasekar07/gitmind?style=for-the-badge&label=Forks"/>
<img src="https://img.shields.io/github/license/ArunChandrasekar07/gitmind?style=for-the-badge"/>
<img src="https://img.shields.io/badge/Version-v1.0-blueviolet?style=for-the-badge"/>

<br/><br/>

<img src="https://img.shields.io/badge/Next.js-16-black?style=flat-square&logo=nextdotjs"/>
<img src="https://img.shields.io/badge/FastAPI-Backend-009688?style=flat-square&logo=fastapi"/>
<img src="https://img.shields.io/badge/Supabase-Database-3ECF8E?style=flat-square&logo=supabase"/>
<img src="https://img.shields.io/badge/AI-Gemini%20%7C%20Groq%20%7C%20OpenRouter-orange?style=flat-square"/>

</div>

---

# ✦ What is GitMind?

GitMind reads a GitHub repository the way a **senior engineer** would — not just commit messages, but the **actual code diffs**.

Paste any public GitHub repository URL and within seconds GitMind generates:

- Plain-English commit explanations  
- Risk classification for each commit  
- Repository health score  
- Engineering insights and warnings  

No setup. No OAuth. No configuration.

```bash
$ paste a github repository url
$ wait < 30 seconds
$ receive engineering intelligence report
```

---

# ✦ Live Demo

<div align="center">

## **[→ Try GitMind Now](https://gitmindai.vercel.app)**

Test with:
`vercel/next.js`
`microsoft/vscode`
`torvalds/linux`

</div>

---

# ✦ Performance Metrics

| Metric | Value |
|---|---:|
| Analysis Time | < 30 sec |
| Parallel Workers | 3–4 |
| AI Providers | 3 |
| Risk Categories | 3 |
| Input | Any Public GitHub Repo |
| Output | Full Engineering Report |

---

# ✦ Features

<table>
<tr>
<td width="50%" valign="top">

### 🧠 Commit Intelligence
Explains every commit in plain English — what changed, why it matters, and potential impact.

### 🛡️ Risk Detection
Classifies commits as **Safe**, **Warning**, or **High Risk** using actual diffs.

### ⚡ Real-Time Streaming
AI analysis streams token-by-token for faster feedback.

</td>
<td width="50%" valign="top">

### 📊 Repository Health Score
A quantified score (0–100) based on commit risks and development signals.

### 🔁 Multi-Model Fallback
Gemini → Groq → OpenRouter for zero downtime.

### 🌍 Public Repo Support
Analyze any public GitHub repository instantly.

</td>
</tr>
</table>

---

# ✦ How It Works

```mermaid
flowchart LR
    A[📋 Paste GitHub URL] --> B[🔗 Fetch Commits]
    B --> C[📄 Read Code Diffs]
    C --> D[🤖 AI Analysis]
    D --> E[⚠️ Risk Detection]
    D --> F[🏷️ Categorization]
    E --> G[📊 Health Score]
    F --> G
    G --> H[✅ Report Generated]
```

| Step | Process |
|------|---------|
| 01 | User pastes GitHub repo URL |
| 02 | GitMind fetches commits + diffs |
| 03 | AI analyzes every diff |
| 04 | Risk + category generated |
| 05 | Health score calculated |
| 06 | Full report displayed |

---

# ✦ Tech Stack

| Layer | Technology |
|---|---|
| Frontend | Next.js 16 · React · TypeScript · Tailwind |
| Backend | FastAPI · Python 3.11 |
| AI Pipeline | Gemini · Groq · OpenRouter |
| Parallel Processing | ThreadPoolExecutor |
| Database | Supabase · PostgreSQL |
| Deployment | Vercel · Render |
| APIs | GitHub REST API |

---

# ✦ Architecture

```text
┌─────────────────┐
│   Next.js App   │
│    Frontend     │
└────────┬────────┘
         │
         ▼
┌─────────────────┐
│ FastAPI Backend │
│ API Orchestrator│
└────────┬────────┘
         │
   ┌─────┴─────┐
   ▼           ▼
GitHub API   AI Router
(commits)    Gemini
(diffs)      Groq
             OpenRouter
         │
         ▼
┌─────────────────┐
│   Supabase DB   │
│ Auth + History  │
└─────────────────┘
```

---

# ✦ Risk Classification

| Level | Meaning | Examples |
|---|---|---|
| 🟢 Safe | Low risk changes | Docs, refactors |
| 🟡 Warning | Moderate risk | Missing checks, regressions |
| 🔴 High Risk | Dangerous changes | SQL injection, leaks, breaking APIs |

---

# ✦ Product Preview

<p align="center">
<img src="https://raw.githubusercontent.com/ArunChandrasekar07/gitmind/main/frontend/public/gitmind.png" width="100%">
</p>

---

# ✦ Getting Started

```bash
git clone https://github.com/ArunChandrasekar07/gitmind
cd gitmind
```

## Backend

```bash
cd backend
pip install -r requirements.txt
uvicorn app.main:app --reload
```

## Frontend

```bash
cd frontend
npm install
npm run dev
```

---

# ✦ Environment Variables

### Backend

```env
APP_NAME=GitMind
ENVIRONMENT=development
DEBUG=True
GITHUB_TOKEN=
GEMINI_API_KEY=
GROQ_API_KEY=
OPENROUTER_API_KEY=
```

### Frontend

```env
NEXT_PUBLIC_API_URL=
NEXT_PUBLIC_SUPABASE_URL=
NEXT_PUBLIC_SUPABASE_ANON_KEY=
```

---

# ✦ Roadmap

- [x] Multi-model fallback  
- [x] Real-time streaming  
- [x] Guest analysis limits  
- [x] Mobile-first redesign  
- [ ] Private repository support  
- [ ] Team dashboards  
- [ ] CI/CD risk gating  
- [ ] PDF report export  

---

# ✦ Contributing

Contributions are welcome.

```bash
1. Fork repository
2. Create feature branch
3. Commit changes
4. Push branch
5. Open Pull Request
```

---

# ✦ License

Distributed under the **MIT License**.

---

<div align="center">

## Built by Arun Chandrasekar

AI Engineer • Backend Engineer • VIT Vellore

**Powered by GitHub API · Gemini · Groq · OpenRouter**

<br/>

[![GitHub stars](https://img.shields.io/github/stars/ArunChandrasekar07/gitmind?style=social)](https://github.com/ArunChandrasekar07/gitmind/stargazers)

### ⭐ If GitMind helped you, consider starring the repo.

</div>
