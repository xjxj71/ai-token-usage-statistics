import "./app.css";
import Widget from "./Widget.svelte";
import { mount } from "svelte";

const app = mount(Widget, { target: document.getElementById("app")! });

export default app;
