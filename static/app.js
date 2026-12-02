// Keep the workflow thread ID so every review resumes the same graph run.
    let currentThreadId = null;

    const stageOrder = [
      "Requirements",
      "Design",
      "Development Plan",
      "Generated Code",
      "QA",
      "Deployment",
    ];

    const requestInput = document.getElementById("requestInput");
    const zipInput = document.getElementById("zipInput");
    const githubInput = document.getElementById("githubInput");
    const fileName = document.getElementById("fileName");
    const fileHint = document.getElementById("fileHint");
    const startButton = document.getElementById("startButton");
    const statusText = document.getElementById("statusText");
    const progressCaption = document.getElementById("progressCaption");
    const reviewPanel = document.getElementById("reviewPanel");
    const stageTitle = document.getElementById("stageTitle");
    const stageBadge = document.getElementById("stageBadge");
    const reviewDescription = document.getElementById("reviewDescription");
    const stageData = document.getElementById("stageData");
    const feedbackInput = document.getElementById("feedbackInput");
    const feedbackBlock = document.getElementById("feedbackBlock");
    const reviewActions = document.getElementById("reviewActions");
    const approveButton = document.getElementById("approveButton");
    const rejectButton = document.getElementById("rejectButton");
    const connectionStatusText = document.getElementById("connectionStatusText");
    const githubLoginButton = document.getElementById("githubLoginButton");
    const githubAccount = document.getElementById("githubAccount");
    const githubAvatar = document.getElementById("githubAvatar");
    const githubUsername = document.getElementById("githubUsername");
    const githubLogoutButton = document.getElementById("githubLogoutButton");
    const ragIndexButton = document.getElementById("ragIndexButton");
    const ragStatusButton = document.getElementById("ragStatusButton");
    const ragAskButton = document.getElementById("ragAskButton");
    const ragQuestionInput = document.getElementById("ragQuestionInput");
    const ragMessages = document.getElementById("ragMessages");
    const ragStatusText = document.getElementById("ragStatusText");

    function setStatus(message, kind = "") {
      statusText.textContent = message;
      statusText.className = `status-line ${kind}`;
    }

    function updateProgress(currentStage, complete = false) {
      const currentIndex = stageOrder.indexOf(currentStage);

      document.querySelectorAll(".step").forEach((step) => {
        const stepIndex = stageOrder.indexOf(step.dataset.stage);
        step.classList.remove("active", "done");

        if (complete || (currentIndex >= 0 && stepIndex < currentIndex)) {
          step.classList.add("done");
          step.querySelector(".step-number").textContent = "✓";
        } else if (stepIndex === currentIndex) {
          step.classList.add("active");
          step.querySelector(".step-number").textContent = String(stepIndex + 1);
        } else {
          step.querySelector(".step-number").textContent = String(stepIndex + 1);
        }
      });

      progressCaption.textContent = complete
        ? "All stages complete"
        : currentStage
          ? `Currently reviewing: ${currentStage}`
          : "Ready when you are";
    }

    async function parseResponse(response) {
      const result = await response.json();

      if (!response.ok) {
        throw new Error(result.detail || "The request could not be completed.");
      }

      return result;
    }

    async function postJson(url, body) {
      const response = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });

      return parseResponse(response);
    }


    // Show RAG activity and errors inside the repository assistant panel.
function setRagStatus(message, kind = "") {
  ragStatusText.textContent = message;
  ragStatusText.className = `status-line ${kind}`;
}

// Require a repository selection before calling any RAG endpoint.
function getSelectedRepository() {
  const repository = githubInput.value.trim();

  if (!repository) {
    throw new Error("Sign in and select a GitHub repository first.");
  }

  return repository;
}

// Add chat text as plain text, so repository content is never treated as HTML.
function addRagMessage(label, text, sources = []) {
  const message = document.createElement("article");
  message.className = "rag-message";

  const heading = document.createElement("strong");
  heading.textContent = label;
  message.appendChild(heading);

  const body = document.createElement("p");
  body.textContent = text;
  message.appendChild(body);

  if (sources.length > 0) {
    const sourceHeading = document.createElement("strong");
    sourceHeading.textContent = "Sources";
    message.appendChild(sourceHeading);

    const sourceList = document.createElement("ul");

    sources.forEach((source) => {
      const item = document.createElement("li");
      const lineRange = source.start_line
        ? `:${source.start_line}${source.end_line ? `-${source.end_line}` : ""}`
        : "";

      item.textContent = `${source.path}${lineRange}`;
      sourceList.appendChild(item);
    });

    message.appendChild(sourceList);
  }

  ragMessages.appendChild(message);
  ragMessages.scrollTop = ragMessages.scrollHeight;
}

// Send the selected GitHub repository to the backend for indexing.
async function indexSelectedRepository() {
  ragIndexButton.disabled = true;
  setRagStatus("Indexing the selected repository. This may take a while...");

  try {
    const repository = getSelectedRepository();
    const result = await postJson("/rag/ingest", {
      repo_full_name: repository,
    });

    setRagStatus(
      `Indexing finished: ${result.files_processed} files and ${result.chunks_stored} code chunks processed.`,
      "success"
    );
  } catch (error) {
    setRagStatus(error.message, "error");
  } finally {
    ragIndexButton.disabled = false;
  }
}

// Ask the backend whether this repository already has a RAG index.
async function checkRepositoryIndex() {
  ragStatusButton.disabled = true;
  setRagStatus("Checking repository index...");

  try {
    const repository = getSelectedRepository();
    const response = await fetch(
      `/rag/status?repo_full_name=${encodeURIComponent(repository)}`
    );
    const result = await parseResponse(response);

    setRagStatus(
      result.ingested
        ? `${result.repository} is indexed and ready for questions.`
        : `${result.repository} has not been indexed yet. Click “Index selected repository” first.`,
      result.ingested ? "success" : ""
    );
  } catch (error) {
    setRagStatus(error.message, "error");
  } finally {
    ragStatusButton.disabled = false;
  }
}

// Ask a question and display Gemini's answer with the code files it used.
async function askRepositoryQuestion() {
  const question = ragQuestionInput.value.trim();

  if (!question) {
    setRagStatus("Type a question about the repository first.", "error");
    ragQuestionInput.focus();
    return;
  }

  ragAskButton.disabled = true;

  try {
    const repository = getSelectedRepository();
    addRagMessage("You", question);
    ragQuestionInput.value = "";
    setRagStatus("Searching the repository and preparing an answer...");

    const result = await postJson("/rag/chat", {
      repo_full_name: repository,
      question,
    });

    addRagMessage("Repository assistant", result.answer, result.sources || []);
    setRagStatus("Answer ready.", "success");
  } catch (error) {
    setRagStatus(error.message, "error");
  } finally {
    ragAskButton.disabled = false;
  }
}

function setRepositoryPlaceholder(message) {
  const option = document.createElement("option");
  option.value = "";
  option.textContent = message;

  githubInput.replaceChildren(option);
  githubInput.disabled = true;
}

async function loadGitHubRepositories() {
  setRepositoryPlaceholder("Loading your public repositories...");

  try {
    const response = await fetch("/auth/repos");
    const result = await parseResponse(response);
    const repositories = result.repositories || [];

    if (repositories.length === 0) {
      setRepositoryPlaceholder("No public repositories found");
      return;
    }

    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Select a repository";
    githubInput.replaceChildren(placeholder);

    repositories.forEach((repository) => {
      const option = document.createElement("option");
      option.value = repository.full_name;
      option.dataset.defaultBranch = repository.default_branch || "";
      option.textContent = `${repository.full_name} · ${repository.default_branch || "default branch"}`;
      githubInput.appendChild(option);
    });

    githubInput.disabled = false;
  } catch (error) {
    setRepositoryPlaceholder("Could not load repositories");
    connectionStatusText.textContent = "Signed in, but repositories could not load";
  }
}

async function refreshAuthUi() {
  try {
    const response = await fetch("/auth/me");
    const result = await parseResponse(response);
    const signedIn = Boolean(result.authenticated && result.user);

    githubLoginButton.hidden = signedIn;
    githubAccount.hidden = !signedIn;

    if (signedIn) {
      connectionStatusText.textContent = `Connected as @${result.user.login}`;
      githubAvatar.src = result.user.avatar_url || "";
      githubUsername.textContent = result.user.login || "GitHub user";
      await loadGitHubRepositories();
    } else {
      connectionStatusText.textContent = "Not connected";
      githubAvatar.removeAttribute("src");
      githubUsername.textContent = "";
      setRepositoryPlaceholder("Sign in to load your repositories");
    }
  } catch (error) {
    connectionStatusText.textContent = "Could not check sign-in";
    githubLoginButton.hidden = false;
    githubAccount.hidden = true;
    setRepositoryPlaceholder("Sign in to load your repositories");
  }
}

async function signOutFromGitHub() {
  githubLogoutButton.disabled = true;

  try {
    const response = await fetch("/auth/logout", { method: "POST" });
    await parseResponse(response);
    await refreshAuthUi();
  } catch (error) {
    connectionStatusText.textContent = error.message;
  } finally {
    githubLogoutButton.disabled = false;
  }
}

    function showReview(result) {
      reviewPanel.hidden = false;
      feedbackInput.value = "";

      if (result.status === "paused") {
        stageTitle.textContent = `${result.stage} review`;
        stageBadge.textContent = result.stage.toUpperCase();
        reviewDescription.textContent =
          "Review this output. Approve it to continue, or request a revision.";
        stageData.textContent = JSON.stringify(result.data, null, 2);
        feedbackBlock.hidden = false;
        reviewActions.hidden = false;
        approveButton.hidden = false;
        rejectButton.hidden = false;
        updateProgress(result.stage);
        setStatus("Your review is needed to continue.");
        return;
      }

      // Once the graph finishes, show the deployment result instead of review controls.
      stageTitle.textContent = "Pipeline complete";
      stageBadge.textContent = "COMPLETE";
      reviewDescription.textContent =
        "The workflow has finished. Here is the deployment result.";
      stageData.textContent = JSON.stringify(result.deploy_output, null, 2);
      feedbackBlock.hidden = true;
      reviewActions.hidden = true;
      updateProgress("Deployment", true);
      setStatus("All stages are complete.", "success");
    }

    async function startPipeline() {
    const requestText = requestInput.value.trim();
    const repository = githubInput.value.trim();
    const selectedOption = githubInput.selectedOptions[0];
    const targetBranch = selectedOption?.dataset.defaultBranch || null;
    const zipFile = zipInput.files[0];

    if (!requestText) {
        setStatus("Describe the feature you want to build.", "error");
        requestInput.focus();
        return;
    }

    if (zipFile && repository) {
        setStatus("Choose a ZIP file or a GitHub repository, not both.", "error");
        return;
    }

    startButton.disabled = true;
    reviewPanel.hidden = true;
    currentThreadId = null;
    setStatus("Preparing your pipeline run...");

    try {
        let codebaseId = null;

        if (zipFile) {
        setStatus("Uploading and scanning the project ZIP...");

        const formData = new FormData();
        formData.append("file", zipFile);

        const uploadResponse = await fetch("/codebase/upload", {
            method: "POST",
            body: formData,
        });
        const uploadResult = await parseResponse(uploadResponse);

        codebaseId = uploadResult.codebase_id;
        setStatus(`Scanned ${uploadResult.file_count} project files.`);
        } else if (repository) {
        setStatus("Fetching and scanning the GitHub repository...");

        const importResult = await postJson("/codebase/github", {
            repository,
            branch: targetBranch,
        });

        codebaseId = importResult.codebase_id;
            setStatus(`Imported ${importResult.file_count} files from GitHub.`);
        }

        const result = await postJson("/pipeline/start", {
        request_text: requestText,
        codebase_id: codebaseId,
        target_repository: repository || null,
        target_branch: targetBranch,
        });

        currentThreadId = result.thread_id;
        showReview(result);
    } catch (error) {
        setStatus(error.message, "error");
    } finally {
        startButton.disabled = false;
    }
    }

    async function sendReviewDecision(approved) {
      if (!currentThreadId) {
        setStatus("There is no active pipeline run to resume.", "error");
        return;
      }

      const feedback = feedbackInput.value.trim();

      if (!approved && !feedback) {
        setStatus("Add feedback describing what should change.", "error");
        feedbackInput.focus();
        return;
      }

      approveButton.disabled = true;
      rejectButton.disabled = true;
      setStatus("Sending your review and resuming the pipeline...");

      try {
        const result = await postJson(
          `/pipeline/${encodeURIComponent(currentThreadId)}/resume`,
          {
            approved,
            feedback: approved ? null : feedback,
          }
        );

        showReview(result);
      } catch (error) {
        setStatus(error.message, "error");
      } finally {
        approveButton.disabled = false;
        rejectButton.disabled = false;
      }
    }

    zipInput.addEventListener("change", () => {
      const file = zipInput.files[0];

      if (file) {
        fileName.textContent = file.name;
        fileHint.textContent = `${(file.size / (1024 * 1024)).toFixed(2)} MB · ZIP project`;
      } else {
        fileName.textContent = "Choose a ZIP file";
        fileHint.textContent = "The project is scanned for relevant files.";
      }
    });

    startButton.addEventListener("click", startPipeline);
    approveButton.addEventListener("click", () => sendReviewDecision(true));
    rejectButton.addEventListener("click", () => sendReviewDecision(false));
    githubLogoutButton.addEventListener("click", signOutFromGitHub);
    ragIndexButton.addEventListener("click", indexSelectedRepository);
    ragStatusButton.addEventListener("click", checkRepositoryIndex);
    ragAskButton.addEventListener("click", askRepositoryQuestion);
refreshAuthUi();
