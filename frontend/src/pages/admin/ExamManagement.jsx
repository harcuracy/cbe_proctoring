import { useEffect, useState } from "react";

import {
  Container,
  Typography,
  Paper,
  TextField,
  Button,
  Box,
  CircularProgress,
} from "@mui/material";

import {
  getExams,
  createExam,
  updateExam,
  deleteExam,
} from "../../services/examService";

import {
  getScoringConfig,
  updateScoringConfig,
} from "../../services/proctorService";

const DEFAULT_SCORING_FIELDS = {
  no_face_points: 5,
  multiple_faces_points: 5,
  head_pose_points: 2,
  severe_head_pose_points: 4,
  looking_away_points: 2,
  talking_points: 3,
  talking_with_person_points: 5,
  silent_reading_points: 0,
  supervisor_interaction_points: 0,
  identity_mismatch_points: 15,
  phone_detected_points: 10,
  heartbeat_gap_points: 10,
  tab_switch_points: 5,
  fullscreen_exit_points: 5,
  focus_lost_points: 3,
  clipboard_attempt_points: 5,
  max_score_threshold: 100,
  max_tab_switches: 3,
};

const SCORING_FIELD_LABELS = [
  ["no_face_points", "No Face Detected Points"],
  ["multiple_faces_points", "Multiple Faces (Seated Peer) Points"],
  ["head_pose_points", "Head / Neck Movement Points"],
  ["severe_head_pose_points", "Severe Head / Neck Turn Points"],
  ["looking_away_points", "Looking Away (Eye Gaze) Points"],
  ["talking_points", "Talking While Looking Away / Loud Talking Points"],
  ["talking_with_person_points", "Talking with Seated Peer Points"],
  ["silent_reading_points", "Silent Reading Mouth Movement Points"],
  ["supervisor_interaction_points", "Standing Supervisor Interaction Points"],
  ["identity_mismatch_points", "Face Identity Mismatch Points"],
  ["phone_detected_points", "Mobile Phone Detected Points"],
  ["heartbeat_gap_points", "Camera Stream Interrupted Points"],
  ["tab_switch_points", "Tab Switch Points"],
  ["fullscreen_exit_points", "Fullscreen Exit Points"],
  ["focus_lost_points", "Window Focus Lost Points"],
  ["clipboard_attempt_points", "Clipboard Copy/Paste Points"],
  ["max_score_threshold", "Auto-Termination Score Threshold"],
  ["max_tab_switches", "Max Tab Switches Before Termination"],
];


function ExamManagement() {

  const [exams, setExams] = useState([]);

  const [loading, setLoading] = useState(true);

  const [editingId, setEditingId] = useState(null);

  const [scoringConfig, setScoringConfig] = useState(DEFAULT_SCORING_FIELDS);
  const [savingScoring, setSavingScoring] = useState(false);

  const [form, setForm] = useState({
    title: "",
    subject: "",
    description: "",
    duration: "",
    total_marks: "",
  });


  const loadScoringConfig = async () => {
    try {
      const data = await getScoringConfig();
      if (data) {
        setScoringConfig({ ...DEFAULT_SCORING_FIELDS, ...data });
      }
    } catch (error) {
      console.error("Failed to load scoring config:", error);
    }
  };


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


  useEffect(() => {

    loadExams();
    loadScoringConfig();

  }, []);


  const handleScoringChange = (event) => {
    const { name, value } = event.target;
    setScoringConfig((prev) => ({
      ...prev,
      [name]: value === "" ? "" : Math.max(0, Number(value)),
    }));
  };


  const handleSaveScoring = async (event) => {
    event.preventDefault();
    setSavingScoring(true);
    try {
      const payload = Object.fromEntries(
        Object.entries(scoringConfig).map(([key, value]) => [
          key,
          value === "" ? DEFAULT_SCORING_FIELDS[key] : Number(value),
        ])
      );
      const updated = await updateScoringConfig(payload);
      setScoringConfig({ ...DEFAULT_SCORING_FIELDS, ...updated });
      alert("Proctoring scoring rules updated.");
    } catch (error) {
      console.error(error);
      alert("Failed to save proctoring scoring rules.");
    } finally {
      setSavingScoring(false);
    }
  };


  const handleChange = (event) => {

    setForm({
      ...form,
      [event.target.name]: event.target.value,
    });

  };


  const clearForm = () => {

    setForm({
      title: "",
      subject: "",
      description: "",
      duration: "",
      total_marks: "",
    });

    setEditingId(null);

  };


  const handleSubmit = async (event) => {

    event.preventDefault();

    try {

      const examData = {
        title: form.title,
        subject: form.subject,
        description: form.description,
        duration: Number(form.duration),
        total_marks: Number(form.total_marks),
      };


      if (editingId) {

        await updateExam(
          editingId,
          examData
        );

        alert("Exam updated successfully.");

      } else {

        await createExam(examData);

        alert("Exam created successfully.");

      }


      clearForm();

      loadExams();

    } catch (error) {

      console.error(error);

      alert("Failed to save exam.");

    }

  };


  const handleEdit = (exam) => {

    setEditingId(exam.id);

    setForm({
      title: exam.title || "",
      subject: exam.subject || "",
      description: exam.description || "",
      duration: exam.duration || "",
      total_marks: exam.total_marks || "",
    });

    window.scrollTo({
      top: 0,
      behavior: "smooth",
    });

  };


  const handleDelete = async (id) => {

    const confirmDelete = window.confirm(
      "Are you sure you want to delete this exam?"
    );

    if (!confirmDelete) return;


    try {

      await deleteExam(id);

      alert("Exam deleted successfully.");

      loadExams();

    } catch (error) {

      console.error(error);

      alert("Failed to delete exam.");

    }

  };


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


  return (

    <Container sx={{ mt: 4, mb: 5 }}>

      <Typography
        variant="h4"
        sx={{ mb: 3 }}
      >
        Exam Management
      </Typography>


      {/* Exam Form */}

      <Paper sx={{ p: 3, mb: 4 }}>

        <Typography
          variant="h6"
          sx={{ mb: 2 }}
        >
          {editingId
            ? "Edit Exam"
            : "Create New Exam"}
        </Typography>


        <Box
          component="form"
          onSubmit={handleSubmit}
        >

          <TextField
            fullWidth
            label="Exam Title"
            name="title"
            value={form.title}
            onChange={handleChange}
            margin="normal"
            required
          />


          <TextField
            fullWidth
            label="Subject"
            name="subject"
            value={form.subject}
            onChange={handleChange}
            margin="normal"
            required
          />


          <TextField
            fullWidth
            label="Description"
            name="description"
            value={form.description}
            onChange={handleChange}
            margin="normal"
            multiline
            rows={3}
          />


          <TextField
            fullWidth
            label="Duration (minutes)"
            name="duration"
            type="number"
            value={form.duration}
            onChange={handleChange}
            margin="normal"
            required
          />


          <TextField
            fullWidth
            label="Total Marks"
            name="total_marks"
            type="number"
            value={form.total_marks}
            onChange={handleChange}
            margin="normal"
            required
          />


          <Box sx={{ mt: 2 }}>

            <Button
              type="submit"
              variant="contained"
            >
              {editingId
                ? "Update Exam"
                : "Create Exam"}
            </Button>


            {editingId && (

              <Button
                sx={{ ml: 2 }}
                variant="outlined"
                onClick={clearForm}
              >
                Cancel
              </Button>

            )}

          </Box>

        </Box>

      </Paper>


      {/* Exam List */}

      <Typography
        variant="h5"
        sx={{ mb: 2 }}
      >
        Existing Exams
      </Typography>


      {exams.length === 0 ? (

        <Paper sx={{ p: 3 }}>

          <Typography>
            No exams found.
          </Typography>

        </Paper>

      ) : (

        exams.map((exam) => (

          <Paper
            key={exam.id}
            sx={{
              p: 3,
              mb: 2,
            }}
          >

            <Typography variant="h6">
              {exam.title}
            </Typography>

            <Typography>
              Subject: {exam.subject}
            </Typography>

            <Typography>
              Description: {exam.description}
            </Typography>

            <Typography>
              Duration: {exam.duration} minutes
            </Typography>

            <Typography>
              Total Marks: {exam.total_marks}
            </Typography>


            <Box sx={{ mt: 2 }}>

              <Button
                variant="contained"
                onClick={() =>
                  handleEdit(exam)
                }
              >
                Edit
              </Button>


              <Button
                sx={{ ml: 2 }}
                variant="contained"
                color="error"
                onClick={() =>
                  handleDelete(exam.id)
                }
              >
                Delete
              </Button>

            </Box>

          </Paper>

        ))

      )}

      {/* Proctoring Violation Points (Admin Configuration) */}
      <Paper sx={{ p: 3, mt: 4 }}>
        <Typography variant="h6" sx={{ mb: 1 }}>
          Proctoring Violation Points (Admin Configuration)
        </Typography>
        <Typography color="text.secondary" sx={{ mb: 2 }}>
          Customize how many suspicious points are added for each offence and when exams auto-terminate.
        </Typography>

        <Box component="form" onSubmit={handleSaveScoring}>
          <Box
            sx={{
              display: "grid",
              gridTemplateColumns: { xs: "1fr", sm: "1fr 1fr" },
              gap: 2,
            }}
          >
            {SCORING_FIELD_LABELS.map(([field, label]) => {
              const minValue =
                field === "max_score_threshold" || field === "max_tab_switches"
                  ? 1
                  : 0;
              return (
                <TextField
                  key={field}
                  fullWidth
                  label={label}
                  name={field}
                  type="number"
                  inputProps={{ min: minValue }}
                  value={scoringConfig[field]}
                  onChange={handleScoringChange}
                  required
                />
              );
            })}
          </Box>

          <Box sx={{ mt: 3 }}>
            <Button
              type="submit"
              variant="contained"
              disabled={savingScoring}
            >
              {savingScoring ? "Saving..." : "Save Proctoring Points"}
            </Button>
          </Box>
        </Box>
      </Paper>

    </Container>

  );

}


export default ExamManagement;