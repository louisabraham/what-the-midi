import { mount } from 'svelte';
import Sources from './Sources.svelte';
import './app.css';

export default mount(Sources, { target: document.getElementById('app') });
