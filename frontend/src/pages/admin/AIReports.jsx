import { useEffect, useMemo, useState } from "react";

import {
  Container,
  Typography,
  Card,
  CardContent,
  Grid,
  Box,
  TextField,
  Button,
  CircularProgress,
  Chip,
  Table,
  TableHead,
  TableRow,
  TableCell,
  TableBody,
  TablePagination,
  FormControl,
  InputLabel,
  Select,
  MenuItem,
} from "@mui/material";

import {
  PieChart,
  Pie,
  Cell,
  Tooltip,
  ResponsiveContainer,
  Legend,
} from "recharts";

import jsPDF from "jspdf";
import autoTable from "jspdf-autotable";

import {
  getAIReports,
  getAISummary,
} from "../../services/aiReportService";

import { downloadAIReport } from "../../services/exportService";

function AIReports() {

  const [loading, setLoading] = useState(true);

  const [reports, setReports] = useState([]);

  const [summary, setSummary] = useState({
    total_events: 0,
    total_points: 0,
    latest_event: "",
    latest_time: "",
  });

  const [search, setSearch] = useState("");

  const [page, setPage] = useState(0);

  const [rowsPerPage, setRowsPerPage] = useState(10);

  const [riskFilter, setRiskFilter] = useState("All");

  useEffect(() => {
    loadReports();
    loadSummary();

    const interval = setInterval(() => {
      loadReports();
      loadSummary();
    }, 5000);

    return () => clearInterval(interval);

  }, []);

  useEffect(() => {
  setPage(0);
}, [search, riskFilter]);

  const loadReports = async () => {
    try {
      const data = await getAIReports();
      setReports(data);
    } catch (error) {
      console.error(error);
    } finally {
      setLoading(false);
    }
  };

  const loadSummary = async () => {
    try {
      const data = await getAISummary();
      setSummary(data);
    } catch (error) {
      console.error(error);
    }
  };

  const filteredReports = useMemo(() => {
    return reports.filter((report) => {
      const matchesSearch = report.event
        .toLowerCase()
        .includes(search.toLowerCase());
  
      const matchesRisk =
        riskFilter === "All" ||
        report.risk === riskFilter;
  
      return matchesSearch && matchesRisk;
    });
  }, [reports, search, riskFilter]);

  const analytics = {
    high: reports.filter((r) => r.risk === "High").length,
  
    medium: reports.filter((r) => r.risk === "Medium").length,
  
    low: reports.filter((r) => r.risk === "Low").length,
  };
  
  const eventCounts = reports.reduce((acc, report) => {
    acc[report.event] = (acc[report.event] || 0) + 1;
    return acc;
  }, {});
  
  const mostCommonEvent =
    Object.entries(eventCounts).sort(
      (a, b) => b[1] - a[1]
    )[0]?.[0] || "No Events";

  const handleChangePage = (event, newPage) => {
    setPage(newPage);
  };

  const handleRowsPerPage = (event) => {
    setRowsPerPage(parseInt(event.target.value, 10));
    setPage(0);
  };

  const exportCSV = () => {

    const rows = [
      ["ID", "Event", "Points", "Created At"],
    ];

    filteredReports.forEach((report) => {
      rows.push([
        report.id,
        report.event,
        report.points,
        report.created_at,
      ]);
    });

    const csvContent = rows
      .map((row) => row.join(","))
      .join("\n");

    const blob = new Blob(
      [csvContent],
      { type: "text/csv;charset=utf-8;" }
    );

    const url = URL.createObjectURL(blob);

    const link = document.createElement("a");

    link.href = url;

    link.download = "ai_reports.csv";

    link.click();
  };

  const exportPDF = () => {

    const doc = new jsPDF();

    doc.setFontSize(18);

    doc.text("AI Monitoring Report", 14, 20);

    autoTable(doc, {
      head: [["ID", "Event", "Points", "Created At"]],
      body: filteredReports.map((report) => [
        report.id,
        report.event,
        report.points,
        report.created_at,
      ]),
      startY: 30,
    });

    doc.save("AI_Report.pdf");
  };

  const chartData = [
    {
      name: "Total Events",
      value: summary.total_events,
    },
    {
      name: "Suspicious Points",
      value: summary.total_points,
    },
  ];

  const COLORS = [
    "#1976d2",
    "#d32f2f",
  ];
  if (loading) {
    return (
      <Container sx={{ mt: 5, textAlign: "center" }}>
        <CircularProgress />
      </Container>
    );
  }

  const handleDownloadCSV = async () => {
    try {
      await downloadAIReport();
    } catch (error) {
      console.error(error);
      alert("Failed to download report.");
    }
  };

  return (
    <Container
      maxWidth="xl"
      sx={{
        mt: 4,
        mb: 6,
      }}
    >
      {/* ================= HEADER ================= */}
  
      <Typography
        variant="h4"
        fontWeight="bold"
        sx={{ mb: 4 }}
      >
        AI Reports Dashboard
      </Typography>
  
  
      {/* ================= SUMMARY CARDS ================= */}
  
      <Grid container spacing={3} sx={{ mb: 4 }}>
  
        <Grid size={{ xs: 12, sm: 6, md: 3 }}>
          <Card
            elevation={4}
            sx={{ height: "100%" }}
          >
            <CardContent>
  
              <Typography
                variant="h6"
                color="text.secondary"
              >
                Total Events
              </Typography>
  
              <Typography
                variant="h3"
                color="primary"
                fontWeight="bold"
                sx={{ mt: 1 }}
              >
                {summary.total_events}
              </Typography>
  
            </CardContent>
          </Card>
        </Grid>
  
  
        <Grid size={{ xs: 12, sm: 6, md: 3 }}>
          <Card
            elevation={4}
            sx={{ height: "100%" }}
          >
            <CardContent>
  
              <Typography
                variant="h6"
                color="text.secondary"
              >
                Suspicious Points
              </Typography>
  
              <Typography
                variant="h3"
                color="error"
                fontWeight="bold"
                sx={{ mt: 1 }}
              >
                {summary.total_points}
              </Typography>
  
            </CardContent>
          </Card>
        </Grid>
  
  
        <Grid size={{ xs: 12, sm: 6, md: 3 }}>
          <Card
            elevation={4}
            sx={{ height: "100%" }}
          >
            <CardContent>
  
              <Typography
                variant="h6"
                color="text.secondary"
              >
                Latest Event
              </Typography>
  
              <Typography
                variant="h6"
                sx={{ mt: 2 }}
              >
                {summary.latest_event || "No Events"}
              </Typography>
  
            </CardContent>
          </Card>
        </Grid>
  
  
        <Grid size={{ xs: 12, sm: 6, md: 3 }}>
          <Card
            elevation={4}
            sx={{ height: "100%" }}
          >
            <CardContent>
  
              <Typography
                variant="h6"
                color="text.secondary"
              >
                Latest Time
              </Typography>
  
              <Typography
                sx={{ mt: 2 }}
              >
                {summary.latest_time
                  ? new Date(
                      summary.latest_time
                    ).toLocaleString()
                  : "No Data"}
              </Typography>
  
            </CardContent>
          </Card>
        </Grid>
  
      </Grid>
  
  
      {/* ================= RISK CARDS ================= */}
  
      <Grid container spacing={3} sx={{ mb: 4 }}>
  
        <Grid size={{ xs: 12, sm: 6, md: 3 }}>
          <Card elevation={3} sx={{ height: "100%" }}>
            <CardContent>
  
              <Typography variant="h6">
                High Risk
              </Typography>
  
              <Typography
                variant="h3"
                color="error"
                fontWeight="bold"
                sx={{ mt: 1 }}
              >
                {analytics.high}
              </Typography>
  
            </CardContent>
          </Card>
        </Grid>
  
  
        <Grid size={{ xs: 12, sm: 6, md: 3 }}>
          <Card elevation={3} sx={{ height: "100%" }}>
            <CardContent>
  
              <Typography variant="h6">
                Medium Risk
              </Typography>
  
              <Typography
                variant="h3"
                color="warning.main"
                fontWeight="bold"
                sx={{ mt: 1 }}
              >
                {analytics.medium}
              </Typography>
  
            </CardContent>
          </Card>
        </Grid>
  
  
        <Grid size={{ xs: 12, sm: 6, md: 3 }}>
          <Card elevation={3} sx={{ height: "100%" }}>
            <CardContent>
  
              <Typography variant="h6">
                Low Risk
              </Typography>
  
              <Typography
                variant="h3"
                color="success.main"
                fontWeight="bold"
                sx={{ mt: 1 }}
              >
                {analytics.low}
              </Typography>
  
            </CardContent>
          </Card>
        </Grid>
  
  
        <Grid size={{ xs: 12, sm: 6, md: 3 }}>
          <Card elevation={3} sx={{ height: "100%" }}>
            <CardContent>
  
              <Typography variant="h6">
                Most Common Event
              </Typography>
  
              <Typography
                variant="h6"
                sx={{ mt: 2 }}
              >
                {mostCommonEvent}
              </Typography>
  
            </CardContent>
          </Card>
        </Grid>
  
      </Grid>
  
  
      {/* ================= CHART ================= */}
  
      <Card
        elevation={3}
        sx={{
          mb: 4,
        }}
      >
        <CardContent>
  
          <Typography
            variant="h5"
            sx={{ mb: 2 }}
          >
            AI Activity Overview
          </Typography>
  
  
          <Box
            sx={{
              width: "100%",
              maxWidth: 650,
              height: 320,
              mx: "auto",
            }}
          >
            <ResponsiveContainer
              width="100%"
              height="100%"
            >
              <PieChart>
  
                <Pie
                  data={chartData}
                  cx="50%"
                  cy="45%"
                  outerRadius={90}
                  innerRadius={40}
                  dataKey="value"
                  nameKey="name"
                  label
                >
                  {chartData.map(
                    (entry, index) => (
                      <Cell
                        key={index}
                        fill={
                          COLORS[
                            index % COLORS.length
                          ]
                        }
                      />
                    )
                  )}
                </Pie>
  
                <Tooltip />
  
                <Legend
                  verticalAlign="bottom"
                />
  
              </PieChart>
            </ResponsiveContainer>
          </Box>
  
        </CardContent>
      </Card>
  
  
      {/* ================= FILTERS / EXPORT ================= */}
  
      <Card
        elevation={2}
        sx={{
          mb: 4,
        }}
      >
        <CardContent>
  
          <Typography
            variant="h6"
            sx={{ mb: 2 }}
          >
            Search & Export
          </Typography>
  
  
          <Box
            sx={{
              display: "flex",
              gap: 2,
              flexWrap: "wrap",
              alignItems: "center",
            }}
          >
  
            <TextField
              label="Search AI Events"
              value={search}
              onChange={(e) =>
                setSearch(e.target.value)
              }
              sx={{
                flex: 1,
                minWidth: 250,
              }}
            />
  
  
            <FormControl
              sx={{
                minWidth: 180,
              }}
            >
              <InputLabel>
                Risk Level
              </InputLabel>
  
              <Select
                value={riskFilter}
                label="Risk Level"
                onChange={(e) =>
                  setRiskFilter(
                    e.target.value
                  )
                }
              >
                <MenuItem value="All">
                  All
                </MenuItem>
  
                <MenuItem value="Low">
                  Low
                </MenuItem>
  
                <MenuItem value="Medium">
                  Medium
                </MenuItem>
  
                <MenuItem value="High">
                  High
                </MenuItem>
              </Select>
            </FormControl>
  
  
            <Button
              variant="contained"
              color="success"
              onClick={exportCSV}
              sx={{
                height: 56,
                minWidth: 140,
              }}
            >
              Export CSV
            </Button>
  
  
            <Button
              variant="contained"
              color="secondary"
              onClick={exportPDF}
              sx={{
                height: 56,
                minWidth: 140,
              }}
            >
              Export PDF
            </Button>
  
  
            <Button
              variant="contained"
              color="success"
              onClick={handleDownloadCSV}
              sx={{
                height: 56,
                minWidth: 190,
              }}
            >
              Download CSV Report
            </Button>
  
          </Box>
  
        </CardContent>
      </Card>
  
  
      {/* ================= EVENT HISTORY ================= */}
  
      <Card elevation={3}>
  
        <CardContent>
  
          <Box
            sx={{
              display: "flex",
              justifyContent:
                "space-between",
              alignItems: "center",
              mb: 2,
              flexWrap: "wrap",
              gap: 1,
            }}
          >
  
            <Typography variant="h5">
              AI Event History
            </Typography>
  
            <Typography
              color="text.secondary"
            >
              Results:{" "}
              {filteredReports.length}
            </Typography>
  
          </Box>
  
  
          <Box
            sx={{
              overflowX: "auto",
            }}
          >
  
            <Table
              sx={{
                minWidth: 750,
              }}
            >
  
              <TableHead>
  
                <TableRow>
  
                  <TableCell>
                    <b>ID</b>
                  </TableCell>
  
                  <TableCell>
                    <b>Event</b>
                  </TableCell>
  
                  <TableCell>
                    <b>Points</b>
                  </TableCell>
  
                  <TableCell>
                    <b>Risk</b>
                  </TableCell>
  
                  <TableCell>
                    <b>Created At</b>
                  </TableCell>
  
                </TableRow>
  
              </TableHead>
  
  
              <TableBody>
  
                {filteredReports
                  .slice(
                    page * rowsPerPage,
                    page * rowsPerPage +
                      rowsPerPage
                  )
                  .map((report) => (
  
                    <TableRow
                      key={report.id}
                      hover
                    >
  
                      <TableCell>
                        {report.id}
                      </TableCell>
  
                      <TableCell>
                        {report.event}
                      </TableCell>
  
                      <TableCell>
                        {report.points}
                      </TableCell>
  
                      <TableCell>
  
                        <Chip
                          label={
                            report.points >= 15
                              ? "High"
                              : report.points >= 8
                              ? "Medium"
                              : "Low"
                          }
                          color={
                            report.points >= 15
                              ? "error"
                              : report.points >= 8
                              ? "warning"
                              : "success"
                          }
                          size="small"
                        />
  
                      </TableCell>
  
                      <TableCell>
                        {new Date(
                          report.created_at
                        ).toLocaleString()}
                      </TableCell>
  
                    </TableRow>
  
                  ))}
  
  
                {filteredReports.length === 0 && (
  
                  <TableRow>
  
                    <TableCell
                      colSpan={5}
                      align="center"
                      sx={{
                        py: 4,
                      }}
                    >
                      No AI Events Found
                    </TableCell>
  
                  </TableRow>
  
                )}
  
              </TableBody>
  
            </Table>
  
          </Box>
  
  
          <TablePagination
            component="div"
            count={
              filteredReports.length
            }
            page={page}
            onPageChange={
              handleChangePage
            }
            rowsPerPage={
              rowsPerPage
            }
            onRowsPerPageChange={
              handleRowsPerPage
            }
            rowsPerPageOptions={[
              5,
              10,
              20,
              50,
            ]}
          />
  
        </CardContent>
  
      </Card>
  
    </Container>
  );
}

export default AIReports;