# ✈️ Tripzy – Your Personal AI Trip Architect

**Plan Smart. Travel Better.**

Tripzy is an AI-powered multi-agent travel planning assistant built using **LangGraph, LangChain, MCP, and Large Language Models (LLMs)**. It simplifies travel planning by coordinating specialized AI agents to research flights, discover hotels, analyze weather conditions, estimate budgets, and generate personalized travel itineraries.

Unlike a traditional chatbot, Tripzy uses a Supervisor-based multi-agent architecture to distribute tasks among specialized agents, coordinate their execution, and combine their results into a comprehensive travel plan.

It also incorporates **Human-in-the-Loop (HITL)** functionality, allowing users to review, approve, or request modifications to an AI-generated draft before receiving the final itinerary.

---

## ✨ Key Features

- **Multi-Agent Architecture:** Specialized agents collaborate to handle different travel-planning tasks.
- **Supervisor Agent:** An intelligent supervisor analyzes user requests and determines which agents should execute.
- **Flight Information:** Retrieves flight information using the AviationStack API.
- **Hotel Discovery:** Helps users explore suitable accommodation options.
- **Weather Information:** Retrieves destination weather information through MCP integrations.
- **Budget Analysis:** Estimates travel expenses and evaluates plans against the user's budget.
- **AI Itinerary Generation:** Creates structured, personalized travel itineraries.
- **Human-in-the-Loop (HITL):** Allows users to review, approve, or request revisions to generated travel plans.
- **Guardrails:** Implements input and output validation to improve the safety and reliability of AI interactions.
- **MCP Integration:** Uses the Model Context Protocol to connect AI agents with external tools and services.
- **Persistent Conversations:** PostgreSQL-backed LangGraph checkpointing maintains workflow state across interactions.
- **LangSmith Tracing:** Supports monitoring and debugging of agent execution.
- **PDF Export:** Allows users to download generated travel plans as PDF documents.

---

## 🏗️ Architecture

Tripzy follows a Supervisor-based multi-agent architecture powered by LangGraph.

### Agent Workflow

1. **User Input:** The user submits a travel request through the web interface.
2. **Guardrails:** The request is validated before processing.
3. **Supervisor Agent:** Analyzes the request and selects the relevant specialized agents.
4. **Specialized Agents:** Execute their assigned tasks.
5. **Result Coordination:** The collected information is used to prepare a draft itinerary.
6. **Human-in-the-Loop:** The user reviews the draft and either approves it or provides revision feedback.
7. **Final Agent:** Generates the final travel response.

### Specialized Agents

| Agent | Responsibility |
|---|---|
| Supervisor Agent | Task analysis and agent coordination |
| Flight Agent | Flight information retrieval |
| Hotel Agent | Hotel discovery |
| Weather Agent | Destination weather information |
| Budget Agent | Travel budget estimation |
| Itinerary Agent | Personalized itinerary generation |
| Human Approval | Draft review and approval |
| Final Agent | Final response generation |

---

## 🛠️ Tech Stack

| Category | Technologies |
|---|---|
| Programming Language | Python 3.11 |
| Backend | FastAPI |
| Agent Framework | LangGraph, LangChain |
| LLM | Groq |
| Tool Integration | Model Context Protocol (MCP) |
| Flight Data | AviationStack API |
| Search | Tavily |
| Database | PostgreSQL |
| Workflow Persistence | LangGraph Postgres Checkpointer |
| Observability | LangSmith |
| Frontend | HTML, CSS, JavaScript |
| PDF Generation | html2pdf.js |

---

## 📁 Project Structure

```text
Tripzy/
│
├── app.py
├── backend.py
├── mcp_client.py
├── custom_weather_mcp.py
│
├── tools/
│   └── flighttool.py
│
├── templates/
│   └── index.html
│
├── static/
│   ├── style.css
│   └── script.js
│
├── requirements.txt
├── .env
└── README.md
```

---

## 🚀 Getting Started

Follow these instructions to run Tripzy locally.

### 1. Clone the Repository

```bash
git clone <YOUR_REPOSITORY_URL>
cd Tripzy
```

### 2. Create a Virtual Environment

Using Conda:

```bash
conda create -n travel python=3.11 -y
```

### 3. Activate the Environment

```bash
conda activate travel
```

### 4. Install Dependencies

```bash
pip install -r requirements.txt
```

### 5. Configure Environment Variables

Create a `.env` file in the root directory and configure the required API credentials and database connection.

```env
# Groq API
GROQ_API_KEY=your_groq_api_key

# AviationStack API
AVIATIONSTACK_API_KEY=your_aviationstack_api_key

# Tavily API
TAVILY_API_KEY=your_tavily_api_key

# PostgreSQL Database
DATABASE_URL=your_postgresql_connection_string

# LangSmith Tracing
LANGCHAIN_TRACING_V2=true
LANGCHAIN_API_KEY=your_langsmith_api_key
LANGCHAIN_PROJECT=Tripzy
```

**Note:** Configure the environment variable names according to the names used in your application code. Some integrations may require additional configuration.

### 6. Run the Application

Start the FastAPI server:

```bash
uvicorn app:app --reload
```

### 7. Open Tripzy

Visit the following URL in your browser:

```text
http://127.0.0.1:8000
```

You can now start planning your trips with Tripzy!

---

## 👤 Human-in-the-Loop (HITL)

One of Tripzy's important features is its Human-in-the-Loop approval mechanism.

Instead of directly presenting an unreviewed itinerary as the final output, Tripzy generates a draft and allows the user to participate in the decision-making process.

**Workflow:**

- Generate a draft travel itinerary.
- Review the proposed travel plan.
- Approve the draft to generate the final response.
- Alternatively, provide feedback to request modifications.

This workflow is implemented using LangGraph's interrupt and resume capabilities, allowing execution to pause and continue after human input.

---

## 🔐 Security & Configuration

- Store API credentials in environment variables.
- Never commit `.env` files or private API keys.
- Configure `.gitignore` to exclude virtual environments, cache files, and sensitive credentials.
- Use guardrails to validate user inputs and generated outputs.

---

## 🔮 Future Enhancements

- Real-time flight availability and fare integration.
- Hotel booking API integration.
- Interactive maps and route visualization.
- Currency conversion and live exchange rates.
- Personalized recommendations based on user preferences.
- Multi-city and international travel optimization.
- Improved agent evaluation and observability.

---

## 👨‍💻 Author

**Gaurav Joshi**

Final-Year B.Tech Computer Science (AI/ML)

[GitHub](https://github.com/Gauravjj) 

---

## 📄 License

This project is developed for educational, experimentation, and portfolio purposes.

