import { useEffect, useRef, useState } from "react";
import {
  Card,
  CardContent,
  Typography,
  Grid,
} from "@mui/material";

import {
  connectWebSocket,
  disconnectWebSocket,
} from "../services/websocketService";

function AIProctor() {
  const videoRef = useRef(null);

  const [aiData, setAIData] = useState({
    face_count: 0,
    eye_status: "Normal",
    head_status: "Straight",
    phone_detected: false,
    suspicious_score: 0,
    latest_event: "None",
  });

  useEffect(() => {
    startCamera();

    connectWebSocket((message) => {
      setAIData(message);
    });

    return () => {
      stopCamera();
      disconnectWebSocket();
    };
  }, []);

  const startCamera = async () => {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: true,
      });

      if (videoRef.current) {
        videoRef.current.srcObject = stream;
      }
    } catch (err) {
      console.error(err);
    }
  };

  const stopCamera = () => {
    if (!videoRef.current) return;

    const stream = videoRef.current.srcObject;

    if (stream) {
      stream.getTracks().forEach((track) => track.stop());
    }
  };

  return (
    <Card sx={{ mb: 3 }}>
      <CardContent>

        <Typography
          variant="h6"
          gutterBottom
        >
          AI Proctor Monitoring
        </Typography>

        <video
          ref={videoRef}
          autoPlay
          muted
          playsInline
          width="100%"
          style={{
            borderRadius: 10,
            marginBottom: 20,
          }}
        />

        <Grid container spacing={2}>

          <Grid item xs={6}>
            <Typography>
              Faces : {aiData.face_count}
            </Typography>
          </Grid>

          <Grid item xs={6}>
            <Typography>
              Eyes : {aiData.eye_status}
            </Typography>
          </Grid>

          <Grid item xs={6}>
            <Typography>
              Head : {aiData.head_status}
            </Typography>
          </Grid>

          <Grid item xs={6}>
            <Typography>
              Phone :
              {aiData.phone_detected ? " Yes" : " No"}
            </Typography>
          </Grid>

          <Grid item xs={6}>
            <Typography>
              Score :
              {aiData.suspicious_score}
            </Typography>
          </Grid>

          <Grid item xs={12}>
            <Typography color="error">
              Latest :
              {aiData.latest_event}
            </Typography>
          </Grid>

        </Grid>

      </CardContent>
    </Card>
  );
}

export default AIProctor;