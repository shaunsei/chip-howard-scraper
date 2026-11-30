from flask import Flask, jsonify, render_template_string
import subprocess
import sys
import os

app = Flask(__name__)


HTML = """
<!DOCTYPE html>
<html lang="en">

<head>

    <meta charset="UTF-8">

    <meta
        name="viewport"
        content="width=device-width, initial-scale=1.0"
    >

    <title>Chip Howard Picks</title>


    <style>

        body {
            font-family: Arial, sans-serif;
            max-width: 700px;
            margin: 0 auto;
            padding: 25px 15px;
            background: #f5f5f5;
            color: #222;
        }


        h1 {
            text-align: center;
            margin-bottom: 25px;
        }


        button {
            width: 100%;
            padding: 16px;
            font-size: 18px;
            font-weight: bold;
            border: none;
            border-radius: 8px;
            cursor: pointer;
            margin-bottom: 12px;
        }


        #runButton {
            background: #007aff;
            color: white;
        }


        #copyButton {
            background: #34c759;
            color: white;
        }


        button:disabled {
            background: #999;
            cursor: not-allowed;
        }


        textarea {
            width: 100%;
            box-sizing: border-box;
            min-height: 500px;
            padding: 12px;
            font-family: monospace;
            font-size: 14px;
            border: 1px solid #ccc;
            border-radius: 8px;
            background: white;
            resize: vertical;
        }


        #status {
            text-align: center;
            margin: 12px 0;
            font-size: 15px;
            min-height: 20px;
        }

    </style>

</head>


<body>


    <h1>Chip Howard Picks</h1>


    <button
        id="runButton"
        onclick="runScraper()"
    >
        Run Latest Picks
    </button>


    <div id="status"></div>


    <textarea
        id="output"
        placeholder="Your picks will appear here..."
        readonly
    ></textarea>


    <button
        id="copyButton"
        onclick="copyPicks()"
        disabled
    >
        Copy for Google Sheets
