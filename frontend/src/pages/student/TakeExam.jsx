import { useEffect, useState } from "react";
import {
  Container,
  Typography,
  Paper,
  CircularProgress,
  Button,
  Box,
  Radio,
  RadioGroup,
  FormControlLabel,
  FormControl,
  Snackbar,
  Alert,
  TextField,
  MenuItem,
} from "@mui/material";

import {
  connectWebSocket,
  disconnectWebSocket,
} from "../../services/websocketService";

import { getAIStatus } from "../../services/aiStatusService";

import {
  getQuestionsByExam,
} from "../../services/questionService";

import { getExams } from "../../services/examService";

import {
  startExam,
  submitExam as submitExamAPI,
} from "../../services/examAttemptService";

import { useNavigate } from "react-router-dom";

import AIProctor from "../../components/AIProctor";

import { getProctorStatus } from "../../services/proctorService";


function TakeExam() {
  const navigate = useNavigate();

  // -----------------------------
  // Exam Selection
  // -----------------------------

  const [exams, setExams] = useState([]);

  const [selectedExam, setSelectedExam] =
    useState("");

  const [examStarted, setExamStarted] =
    useState(false);

  // -----------------------------
  // Questions
  // -----------------------------

  const [questions, setQuestions] =
    useState([]);

  const [loading, setLoading] =
    useState(true);

  const [startingExam, setStartingExam] =
    useState(false);

  const [currentQuestion, setCurrentQuestion] =
    useState(0);

  const [answers, setAnswers] =
    useState({});

  // -----------------------------
  // Timer
  // -----------------------------

  const [timeLeft, setTimeLeft] =
    useState(300);

  // -----------------------------
  // Submission
  // -----------------------------

  const [submitted, setSubmitted] =
    useState(false);

  const [openSnackbar, setOpenSnackbar] =
    useState(false);

  const [attemptId, setAttemptId] =
    useState(null);

  // -----------------------------
  // AI Status
  // -----------------------------

  const [aiStatus, setAIStatus] = useState({
    face_count: 0,
    eye_status: "Normal",
    head_status: "Straight",
    phone_detected: false,
    suspicious_score: 0,
    latest_event: "None",
  });


  // ==========================================
  // LOAD AVAILABLE EXAMS
  // ==========================================

  useEffect(() => {
    loadExams();
  }, []);


  const loadExams = async () => {
    try {
      const data = await getExams();

      setExams(data);
    } catch (error) {
      console.error(error);
      alert("Failed to load exams.");
    } finally {
      setLoading(false);
    }
  };


  // ==========================================
  // START SELECTED EXAM
  // ==========================================

  const handleStartExam = async () => {
    if (!selectedExam) {
      alert("Please select an exam.");
      return;
    }

    try {
      setStartingExam(true);

      // Load ONLY questions belonging
      // to selected exam
      const questionData =
        await getQuestionsByExam(selectedExam);

      if (questionData.length === 0) {
        alert(
          "No questions available for this exam."
        );

        return;
      }

      // Start attempt using same exam ID
      const attempt =
        await startExam(Number(selectedExam));

      setAttemptId(attempt.id);

      setQuestions(questionData);

      setCurrentQuestion(0);
      setAnswers({});
      setSubmitted(false);

      // Use selected exam duration
      const exam = exams.find(
        (item) =>
          Number(item.id) ===
          Number(selectedExam)
      );

      if (exam?.duration) {
        setTimeLeft(
          Number(exam.duration) * 60
        );
      } else {
        setTimeLeft(300);
      }

      setExamStarted(true);

    } catch (error) {
      console.error(error);

      alert(
        error.response?.data?.detail ||
        "Failed to start exam."
      );
    } finally {
      setStartingExam(false);
    }
  };


  // ==========================================
  // TIMER
  // ==========================================

  useEffect(() => {
    if (!examStarted) return;

    if (submitted) return;

    if (timeLeft <= 0) {
      submitExam();
      return;
    }

    const timer = setInterval(() => {
      setTimeLeft((prev) => prev - 1);
    }, 1000);

    return () => clearInterval(timer);

  }, [timeLeft, submitted, examStarted]);


  // ==========================================
  // AI STATUS + WEBSOCKET
  // ==========================================

  useEffect(() => {
    if (!examStarted) return;

    loadAIStatus();

    connectWebSocket((message) => {
      setAIStatus(message);
    });

    return () => {
      disconnectWebSocket();
    };

  }, [examStarted]);


  // ==========================================
  // PROCTOR TERMINATION CHECK
  // ==========================================

  useEffect(() => {
    if (!examStarted || !attemptId) return;

    const interval = setInterval(async () => {
      try {
        const data =
          await getProctorStatus();

        if (
          data.terminate_exam &&
          !submitted
        ) {
          alert(
            "Exam terminated due to suspicious activity."
          );

          submitExam();
        }

      } catch (error) {
        console.error(error);
      }

    }, 3000);

    return () => clearInterval(interval);

  }, [
    submitted,
    attemptId,
    examStarted,
  ]);


  // ==========================================
  // LOAD AI STATUS
  // ==========================================

  const loadAIStatus = async () => {
    try {
      const data = await getAIStatus();

      setAIStatus(data);

    } catch (error) {
      console.error(error);
    }
  };


  // ==========================================
  // TIMER FORMAT
  // ==========================================

  const formatTime = (seconds) => {
    const mins =
      Math.floor(seconds / 60);

    const secs =
      seconds % 60;

    return `${mins}:${secs
      .toString()
      .padStart(2, "0")}`;
  };


  // ==========================================
  // ANSWER
  // ==========================================

  const handleAnswerChange = (event) => {
    if (submitted) return;

    setAnswers({
      ...answers,

      [questions[currentQuestion].id]:
        event.target.value,
    });
  };


  // ==========================================
  // SUBMIT EXAM
  // ==========================================

  const submitExam = async () => {
    if (submitted || !attemptId) {
      return;
    }

    try {
      const formattedAnswers =
        Object.entries(answers).map(
          ([
            questionId,
            selectedAnswer,
          ]) => ({
            question_id:
              Number(questionId),

            selected_answer:
              selectedAnswer,
          })
        );

      await submitExamAPI(
        attemptId,
        formattedAnswers
      );

      setSubmitted(true);

      setOpenSnackbar(true);

      setTimeout(() => {
        navigate(
          `/student/result/${attemptId}`
        );
      }, 1500);

    } catch (error) {
      console.error(error);

      alert("Failed to submit exam.");
    }
  };


  // ==========================================
  // LOADING
  // ==========================================

  if (loading) {
    return (
      <Container
        sx={{
          mt: 5,
          textAlign: "center",
        }}
      >
        <CircularProgress />
      </Container>
    );
  }


  // ==========================================
  // EXAM SELECTION PAGE
  // ==========================================

  if (!examStarted) {
    return (
      <Container
        maxWidth="sm"
        sx={{ mt: 6 }}
      >
        <Paper
          elevation={3}
          sx={{ p: 4 }}
        >
          <Typography
            variant="h4"
            gutterBottom
          >
            Select Exam
          </Typography>

          <Typography
            color="text.secondary"
            sx={{ mb: 3 }}
          >
            Choose the examination you
            want to take.
          </Typography>


          {exams.length === 0 ? (
            <Typography>
              No exams available.
            </Typography>
          ) : (
            <>
              <TextField
                select
                fullWidth
                label="Select Exam"
                value={selectedExam}
                onChange={(e) =>
                  setSelectedExam(
                    e.target.value
                  )
                }
              >
                {exams.map((exam) => (
                  <MenuItem
                    key={exam.id}
                    value={exam.id}
                  >
                    {exam.title}
                    {" - "}
                    {exam.subject}
                  </MenuItem>
                ))}
              </TextField>


              {selectedExam && (
                <Box
                  sx={{
                    mt: 3,
                    p: 2,
                    bgcolor: "#f5f5f5",
                    borderRadius: 2,
                  }}
                >
                  {(() => {
                    const exam =
                      exams.find(
                        (item) =>
                          Number(item.id) ===
                          Number(selectedExam)
                      );

                    if (!exam) {
                      return null;
                    }

                    return (
                      <>
                        <Typography
                          variant="h6"
                        >
                          {exam.title}
                        </Typography>

                        <Typography>
                          Subject:{" "}
                          {exam.subject}
                        </Typography>

                        <Typography>
                          Duration:{" "}
                          {exam.duration} minutes
                        </Typography>

                        <Typography>
                          Total Marks:{" "}
                          {exam.total_marks}
                        </Typography>

                        {exam.description && (
                          <Typography
                            sx={{ mt: 1 }}
                            color="text.secondary"
                          >
                            {exam.description}
                          </Typography>
                        )}
                      </>
                    );
                  })()}
                </Box>
              )}


              <Button
                fullWidth
                variant="contained"
                size="large"
                sx={{ mt: 3 }}
                disabled={
                  !selectedExam ||
                  startingExam
                }
                onClick={
                  handleStartExam
                }
              >
                {startingExam
                  ? "Starting Exam..."
                  : "Start Selected Exam"}
              </Button>


              <Button
                fullWidth
                variant="outlined"
                sx={{ mt: 2 }}
                onClick={() =>
                  navigate(
                    "/student/dashboard"
                  )
                }
              >
                Back to Dashboard
              </Button>
            </>
          )}

        </Paper>
      </Container>
    );
  }


  // ==========================================
  // NO QUESTIONS
  // ==========================================

  if (questions.length === 0) {
    return (
      <Container sx={{ mt: 5 }}>
        <Typography variant="h6">
          No questions available.
        </Typography>
      </Container>
    );
  }


  const question =
    questions[currentQuestion];

  const currentExam =
    exams.find(
      (exam) =>
        Number(exam.id) ===
        Number(selectedExam)
    );


  // ==========================================
  // EXAM PAGE
  // ==========================================

  return (
    <>
      <Container
        maxWidth="md"
        sx={{ mt: 5, mb: 5 }}
      >
        <Paper
          elevation={3}
          sx={{ p: 4 }}
        >

          {/* HEADER */}

          <Box
            sx={{
              display: "flex",
              justifyContent:
                "space-between",
              alignItems: "center",
              mb: 1,
              gap: 2,
              flexWrap: "wrap",
            }}
          >
            <Box>
              <Typography variant="h5">
                {currentExam?.title ||
                  "Online Examination"}
              </Typography>

              <Typography
                color="text.secondary"
              >
                {currentExam?.subject}
              </Typography>
            </Box>


            <Typography
              variant="h6"
              color={
                timeLeft <= 60
                  ? "error"
                  : "primary"
              }
              fontWeight="bold"
            >
              Time Left:{" "}
              {formatTime(timeLeft)}
            </Typography>
          </Box>


          <Box sx={{ mb: 3 }}>
            <AIProctor />
          </Box>


          {/* LIVE AI */}

          <Box
            sx={{
              mt: 2,
              mb: 3,
              p: 2,
              bgcolor: "#f5f5f5",
              borderRadius: 2,
            }}
          >
            <Typography variant="h6">
              Live AI Monitoring
            </Typography>

            <Typography>
              Faces:{" "}
              {aiStatus.face_count ?? 0}
            </Typography>

            <Typography>
              Eyes:{" "}
              {aiStatus.eye_status ||
                "No Data"}
            </Typography>

            <Typography>
              Head:{" "}
              {aiStatus.head_status ||
                "No Data"}
            </Typography>

            <Typography>
              Phone:
              {aiStatus.phone_detected
                ? " Yes"
                : " No"}
            </Typography>

            <Typography color="error">
              Suspicious Score:{" "}
              {aiStatus.suspicious_score ??
                0}
            </Typography>

            <Typography>
              Latest Event:{" "}
              {aiStatus.latest_event ||
                "None"}
            </Typography>
          </Box>


          {/* QUESTION */}

          <Typography
            variant="h6"
            color="primary"
            gutterBottom
          >
            Question{" "}
            {currentQuestion + 1} of{" "}
            {questions.length}
          </Typography>


          <Typography
            variant="h5"
            sx={{ mb: 3 }}
          >
            {question.question}
          </Typography>


          <FormControl fullWidth>
            <RadioGroup
              value={
                answers[question.id] ||
                ""
              }
              onChange={
                handleAnswerChange
              }
            >

              <FormControlLabel
                value="A"
                control={
                  <Radio
                    disabled={submitted}
                  />
                }
                label={`A. ${question.option_a}`}
              />

              <FormControlLabel
                value="B"
                control={
                  <Radio
                    disabled={submitted}
                  />
                }
                label={`B. ${question.option_b}`}
              />

              <FormControlLabel
                value="C"
                control={
                  <Radio
                    disabled={submitted}
                  />
                }
                label={`C. ${question.option_c}`}
              />

              <FormControlLabel
                value="D"
                control={
                  <Radio
                    disabled={submitted}
                  />
                }
                label={`D. ${question.option_d}`}
              />

            </RadioGroup>
          </FormControl>


          {/* PREVIOUS / NEXT */}

          <Box
            sx={{
              display: "flex",
              justifyContent:
                "space-between",
              mt: 4,
            }}
          >
            <Button
              variant="contained"
              disabled={
                submitted ||
                currentQuestion === 0
              }
              onClick={() =>
                setCurrentQuestion(
                  currentQuestion - 1
                )
              }
            >
              Previous
            </Button>


            <Button
              variant="contained"
              disabled={
                submitted ||
                currentQuestion ===
                  questions.length - 1
              }
              onClick={() =>
                setCurrentQuestion(
                  currentQuestion + 1
                )
              }
            >
              Next
            </Button>
          </Box>


          {/* ANSWERED COUNT */}

          <Box sx={{ mt: 3 }}>
            <Typography
              variant="subtitle1"
              color="primary"
              fontWeight="bold"
            >
              Answered:{" "}
              {Object.keys(answers).length}
              {" / "}
              {questions.length}
            </Typography>
          </Box>


          {/* SUBMIT */}

          <Box
            sx={{
              mt: 4,
              textAlign: "center",
            }}
          >
            <Button
              variant="contained"
              color="success"
              size="large"
              onClick={submitExam}
              disabled={submitted}
            >
              {submitted
                ? "Exam Submitted"
                : "Submit Exam"}
            </Button>
          </Box>

        </Paper>
      </Container>


      <Snackbar
        open={openSnackbar}
        autoHideDuration={4000}
        onClose={() =>
          setOpenSnackbar(false)
        }
        anchorOrigin={{
          vertical: "top",
          horizontal: "right",
        }}
      >
        <Alert
          onClose={() =>
            setOpenSnackbar(false)
          }
          severity="success"
          variant="filled"
          sx={{ width: "100%" }}
        >
          Exam submitted successfully!
        </Alert>
      </Snackbar>
    </>
  );
}


export default TakeExam;