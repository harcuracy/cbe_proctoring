import axios from "axios";

const API =
"http://127.0.0.1:8000/attempt-details";

export const getAttemptDetails = async(id)=>{

    const token =
    localStorage.getItem("token");

    const response =
    await axios.get(`${API}/${id}`,{

        headers:{
            Authorization:`Bearer ${token}`
        }

    });

    return response.data;

}